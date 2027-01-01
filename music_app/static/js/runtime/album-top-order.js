// The order of an Album Top: its position numbers, the gallery header's sort menu, the settings its dialogs share,
// and arranging it by hand, with the small gallery that opens for it.
const ALBUM_TOP_ORDERS = [
  { value: 'original', label: 'Original order' }, { value: 'year', label: 'Year' }, { value: 'artist', label: 'Artist' },
];
const ALBUM_TOP_BY_HAND = 'custom';
const ALBUM_TOP_RATED = [{ value: '1', label: 'Rated' }, { value: '0', label: 'Not rated' }];
// The switches of the windows, each with when it means something.
const ALBUM_TOP_SWITCHES = [
  { key: 'show_positions', label: 'Show position numbers in the gallery' },
  // How the numbers look is set on a top that exists, where it can be seen (owner 2027-01-01): `made`.
  { key: 'positions_on_cover', label: 'Put the numbers on the covers', made: true, applies: ({ show_positions: shown }) => shown },
  { key: 'shade_positions', label: 'Dark shade behind the numbers on covers', note: 'Off: only the numbers, with a thin outline', made: true,
    applies: ({ show_positions: shown, positions_on_cover: onCover }) => shown && onCover },
  { key: 'group_artists', label: 'Group albums by artist', applies: ({ order }) => order === 'artist' },
  { key: 'load_new_albums', label: 'Automatically load new albums from the artists in the top', note: 'Will load extended families to the top' },
];
const NEW_ALBUM_TOP_SETTINGS = { order: 'original', show_positions: true, positions_on_cover: false, shade_positions: true, group_artists: false, load_new_albums: false };

function shownAlbumTop() {
  return resolveViewAlbumTop(state.view) ? state.view.album_top || null : null;
}

function albumTopSummaryHtml(count, top) {
  return top.rated ? `<span>${Number(top.rated_count || 0).toLocaleString('en-US')} of ${savedListCount('album-tops', count)}</span>`
    : savedListSummaryHtml('album-tops', count, top.seconds);
}

// Reads the gallery on screen again: its filter stays, its scroll too when asked.
function reloadAlbumTop(options = {}) {
  const top = shownAlbumTop();
  return top ? showAlbumTopGallery({ selected_album_top: top.ref, album_top_rated: resolveViewAlbumTopRated(state.view) }, false, options) : null;
}

async function changeAlbumTop(ref, settings, options = {}) {
  await changeSavedList('album-tops', 'PATCH', ref, settings);
  // What the live feed will report is then already known, so the gallery is read once.
  await loadSavedLists('album-tops', { fresh: true });
  if (shownAlbumTop()?.ref === ref) await reloadAlbumTop(options);
}

// ---- The gallery header

// Kept in step with the gallery on screen; called at every scroll, so it changes only what differs.
function syncAlbumTopActions(bar, top) {
  const edit = bar.querySelector('[data-edit-saved-list]');
  const sort = bar.querySelector('[data-album-top-sort]');
  if (!top) {
    edit?.remove();
    sort?.remove();
  } else if (!sort) {
    bar.querySelector('.gallery-bar__actions')?.insertAdjacentHTML('afterbegin', savedListEditButtonHtml('album-tops', 'gallery-action-button') + ButtonComponent.renderActionButton({
      icon: 'sort', ariaLabel: 'Sort albums', title: 'Sort albums', className: 'gallery-action-button',
      attributes: { 'data-album-top-sort': true, 'aria-haspopup': 'menu', 'aria-expanded': 'false' },
    }));
  }
  if (albumTopArranging && albumTopArranging.ref !== top?.ref) albumTopArranging.close();
  holdAlbumsWithTouch(Boolean(top));
}

// The phone has no sort button: its view button offers the filter, and Edit the order.
function syncAlbumTopRatedButtons(buttons) {
  const shown = Boolean(shownAlbumTop()) && usesMobilePageLayout();
  buttons.forEach((button) => {
    button.hidden = !shown;
    button.setAttribute('aria-pressed', String(shown && resolveViewAlbumTopRated(state.view) === button.dataset.albumTopRated));
  });
}

function toggleAlbumTopRated(value) {
  const top = shownAlbumTop();
  if (!top) return;
  void showAlbumTopGallery({ selected_album_top: top.ref, album_top_rated: resolveViewAlbumTopRated(state.view) === value ? '' : value });
}

function albumTopSortRowHtml({ value, label }, selected, role, attribute) {
  return `<button class="utility-problem-filter-option${selected ? ' is-selected' : ''}" type="button" role="${role}" aria-checked="${selected}" ${attribute}="${value}"><span class="utility-problem-filter-check" aria-hidden="true">${
    selected ? '<svg viewBox="0 0 16 16"><path d="M3.5 8.5 6.5 11.5 12.5 4.5"/></svg>' : ''}</span><span class="utility-problem-filter-label">${label}</span></button>`;
}

function albumTopSortMenu() {
  let menu = document.getElementById('album-top-sort-menu');
  if (menu) return menu;
  menu = document.createElement('div');
  Object.assign(menu, { id: 'album-top-sort-menu', className: 'gallery-anchored-menu', hidden: true });
  Object.entries({ role: 'menu', 'aria-label': 'Sort albums', 'data-trigger-anchor-context': 'content' })
    .forEach(([name, value]) => menu.setAttribute(name, value));
  document.body.append(menu);
  menu.addEventListener('click', (event) => {
    const row = event.target.closest('[data-album-top-order], [data-album-top-filter]');
    if (!row) return;
    closeGalleryMainSurface(true);
    if (row.dataset.albumTopFilter) toggleAlbumTopRated(row.dataset.albumTopFilter);
    else void sortAlbumTop(row.dataset.albumTopOrder);
  });
  return menu;
}

function openAlbumTopSortMenu(anchor) {
  const top = shownAlbumTop();
  if (!top) return;
  const menu = albumTopSortMenu();
  const offered = top.arranged ? [...ALBUM_TOP_ORDERS, { value: ALBUM_TOP_BY_HAND, label: 'By hand' }] : ALBUM_TOP_ORDERS;
  const orders = savedListAllowed('album-tops', 'manage')
    ? `${offered.map((order) => albumTopSortRowHtml(order, order.value === top.order, 'menuitemradio', 'data-album-top-order')).join('')}<div class="account-menu-separator" role="separator"></div>` : '';
  menu.innerHTML = orders + ALBUM_TOP_RATED.map((filter) => (
    albumTopSortRowHtml(filter, filter.value === resolveViewAlbumTopRated(state.view), 'menuitemcheckbox', 'data-album-top-filter'))).join('');
  openGalleryMainSurface('album-top-sort', anchor, menu);
}

async function sortAlbumTop(order) {
  const top = shownAlbumTop();
  if (!top || top.order === order) return;
  await changeAlbumTop(top.ref, { order }).catch((error) => showToast(error.message, 'error', 3200));
}

// ---- The settings in the New, Edit and Import windows

// Each order is a small drawing of three covers in it; by hand, the middle one is lifted off its place.
const ALBUM_TOP_ORDER_MARKS = { original: ['1', '2', '3'], year: ['’71', '’84', '’99'], artist: ['A', 'B', 'C'] };

function albumTopOrderDrawingHtml(order) {
  const square = (x, text = '') => `<rect x="${x}" y="8" width="21" height="21" rx="4"/>${text && `<text x="${x + 10.5}" y="22.5">${text}</text>`}`;
  const marks = ALBUM_TOP_ORDER_MARKS[order];
  return `<svg viewBox="0 0 76 36" aria-hidden="true">${marks ? marks.map((text, index) => square(2.5 + index * 25, text)).join('')
    : `${square(2.5)}<rect class="is-place" x="27.5" y="8" width="21" height="21" rx="4"/>${square(52.5)}<g class="is-lifted" transform="rotate(9 42 13)">${square(31)}</g>`}</svg>`;
}

// By hand shows once the albums were dragged into an order, and then brings that order back.
function albumTopOrderPickerHtml(order, arranged = order === ALBUM_TOP_BY_HAND) {
  const tile = (value, label, attribute) => `<button class="album-top-order" type="button" aria-pressed="${value === order}" ${attribute}>${albumTopOrderDrawingHtml(value)}<span>${label}</span></button>`;
  return `<div class="album-top-orders" role="group" aria-label="Order">${
    ALBUM_TOP_ORDERS.map(({ value, label }) => tile(value, label, `data-album-top-order-choice="${value}"`)).join('')}${
    tile(ALBUM_TOP_BY_HAND, 'By hand', `data-album-top-order-choice="${ALBUM_TOP_BY_HAND}"${arranged ? '' : ' hidden'}`)}</div>`;
}

function showAlbumTopOrder(content, order, arranged = false) {
  content.querySelectorAll('.album-top-order').forEach((tile) => {
    const value = tile.dataset.albumTopOrderChoice;
    tile.setAttribute('aria-pressed', String(value === order));
    if (value === ALBUM_TOP_BY_HAND) tile.hidden = !arranged;
  });
}

function albumTopSwitchesOf(settings) {
  return Object.fromEntries(ALBUM_TOP_SWITCHES.map(({ key }) => [key, Boolean(settings[key])]));
}

// The chosen order, and the switches that mean something with it.
function showAlbumTopSettings(content, settings) {
  showAlbumTopOrder(content, settings.order, settings.arranged);
  ALBUM_TOP_SWITCHES.forEach(({ key, applies }) => {
    const toggle = content.querySelector(`#album-top-${key}`);
    if (!toggle) return;
    toggle.hidden = applies?.(settings) === false;
    toggle.setAttribute('aria-checked', String(settings[key]));
  });
}

// `made`: the top exists. Its order is then chosen from its gallery's sort menu, and the look of its numbers here;
// a new top has the order to choose, and no numbers to look at yet.
function albumTopSettingsHtml(settings, { made = false } = {}) {
  return `${made ? '' : `<div class="saved-list-form__field"><span>Order</span>${albumTopOrderPickerHtml(settings.order, settings.arranged)}</div>`}
    <div class="album-top-switches">${ALBUM_TOP_SWITCHES.filter((one) => made || !one.made)
    .map(({ key, label, note }) => buildGallerySwitchHtml({ id: `album-top-${key}`, label, note })).join('')}</div>`;
}

// The albums a dialog holds, as the server will sort them once saved.
function sortAlbumTopEntries(entries, order) {
  const text = (value) => String(value || '');
  const artist = (item) => text(item.artist_sort ?? item.artist).toLowerCase();
  const byArtist = (a, b) => artist(a).localeCompare(artist(b));
  const byYear = (a, b) => (a.year || Infinity) - (b.year || Infinity) || (a.released ? 0 : 1) - (b.released ? 0 : 1)
    || text(a.released).localeCompare(text(b.released));
  const byTitle = (a, b) => text(a.title).toLowerCase().localeCompare(text(b.title).toLowerCase());
  const compare = {
    original: [(a, b) => (a.position ?? Infinity) - (b.position ?? Infinity)],
    year: [byYear, byArtist, byTitle], artist: [byArtist, byYear, byTitle],
    [ALBUM_TOP_BY_HAND]: [(a, b) => (a.own_place ?? Infinity) - (b.own_place ?? Infinity)],
  }[order];
  return [...entries].sort((a, b) => compare.reduce((found, by) => found || by(a, b) || 0, 0));
}

// ---- Moving one album of a grid by hand; a list is a grid of one column

const ALBUM_CARRY_EDGE_PX = 64;
// Pixels a second at the edge itself; more further past it, and up to three times that while it is held there.
const ALBUM_CARRY_SCROLL_SPEED = 700;
const ALBUM_CARRY_FASTEST = 6000;
const ALBUM_CARRY_START_PX = 4;
// A carried cover leans the way it is moved, the further the faster: degrees for each pixel a millisecond, and at most.
const ALBUM_CARRY_LEAN = 11;
const ALBUM_CARRY_LEAN_MOST = 16;
let albumCarry = null;

function centreOfElement(element) {
  const { left, top, width, height } = element.getBoundingClientRect();
  return { x: left + width / 2, y: top + height / 2 };
}

// Where in the grid a point is. The offsets are the layout's own: what is still sliding to its place does not count.
// `known` keeps the grid's measures for the one carrying: they are read once, not at every frame.
function gridIndexAt(grid, { x, y }, at, known = {}) {
  const items = grid.children;
  if (grid.matches?.('.compact-data-table-body')) return rowIndexAt(grid, y, at);
  if (known.grid !== grid || known.count !== items.length || known.across !== grid.clientWidth) {
    const first = items[0];
    const style = getComputedStyle(grid);
    const columns = Math.min(items.length, style.gridTemplateColumns.split(' ').length);
    Object.assign(known, {
      grid, count: items.length, across: grid.clientWidth, columns, left: first.offsetLeft, top: first.offsetTop,
      width: columns > 1 ? items[1].offsetLeft - first.offsetLeft : first.offsetWidth,
      height: items.length > columns ? items[columns].offsetTop - first.offsetTop : first.offsetHeight + (parseFloat(style.rowGap) || 0),
    });
  }
  const { columns, width, height } = known;
  const box = grid.getBoundingClientRect();
  const column = Math.floor((x - box.left - known.left) / width);
  const row = Math.floor((y - box.top + grid.scrollTop - known.top) / height);
  return Math.max(0, Math.min(items.length - 1, Math.max(0, row) * columns + Math.max(0, Math.min(columns - 1, column))));
}

// The rows of a table differ in height. The moved one, at `at`, passes a taller row only once its own place would
// then be under the pointer: they would change places back and forth otherwise.
function rowIndexAt(table, y, at) {
  const rows = table.children;
  const reached = y - table.getBoundingClientRect().top + rows[0].offsetTop;
  let low = 0;
  let high = rows.length - 1;
  while (low < high) {
    const middle = Math.ceil((low + high) / 2);
    if (rows[middle].offsetTop <= reached) low = middle;
    else high = middle - 1;
  }
  const { offsetTop: top, offsetHeight: height } = rows[low];
  const own = rows[at].offsetHeight;
  if (low > at && reached < top + height - own) return low - 1;
  return low < at && reached > top + own ? low + 1 : low;
}

// Moves the others past `item`, which itself never leaves the page: a finger on it would lose its hold.
function moveInGrid(grid, item, from, to) {
  if (from === to) return;
  const first = Math.min(from, to);
  const last = Math.max(from, to);
  const passed = [...grid.children].slice(first, last + 1).filter((other) => other !== item);
  const before = passed.map((other) => [other.offsetLeft, other.offsetTop]);
  if (to > from) grid.insertBefore(gridFragment(passed), item);
  else item.after(gridFragment(passed));
  // Only what moved has a new number.
  for (let index = first; index <= last; index += 1) grid.children[index].querySelector('[data-album-number]').textContent = String(index + 1);
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  passed.forEach((other, index) => {
    const [left, top] = before[index];
    other.animate([{ transform: `translate(${left - other.offsetLeft}px, ${top - other.offsetTop}px)` }, { transform: 'none' }], { duration: 170, easing: 'ease-out' });
  });
}

function gridFragment(items) {
  const fragment = document.createDocumentFragment();
  fragment.append(...items);
  return fragment;
}

function moveInGridByKey(event, grid, item) {
  const columns = getComputedStyle(grid).gridTemplateColumns.split(' ').length;
  const step = { ArrowUp: -columns, ArrowDown: columns, ...(columns > 1 ? { ArrowLeft: -1, ArrowRight: 1 } : {}) }[event.key];
  if (!step) return false;
  event.preventDefault();
  const from = [...grid.children].indexOf(item);
  const to = Math.max(0, Math.min(grid.children.length - 1, from + step));
  moveInGrid(grid, item, from, to);
  item.scrollIntoView({ block: 'nearest' });
  return from !== to;
}

function scrollerOfElement(element) {
  for (let parent = element; parent; parent = parent.parentElement) {
    if (parent.scrollHeight > parent.clientHeight && /auto|scroll/.test(getComputedStyle(parent).overflowY)) return parent;
  }
  return null;
}

// `lifted` is what follows the pointer; `item`, its place, stays in the grid. Without a grid the album only waits,
// lifted, until `enter` gives it one. `onEnd` hears whether it has another place now. `elsewhere` may take it outside the grid:
// while its `follow` says so, `item` is back in its old place, and `end` hears whether it was let go there.
function carryAlbum(event, { lifted, item = null, grid = null, elsewhere = null, onEnd }) {
  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const pointer = { x: event.clientX, y: event.clientY };
  const listening = new AbortController();
  const listener = { capture: true, signal: listening.signal };
  const shift = { x: 0, y: 0, scale: 1 };
  let start = { ...pointer };
  let moved = false;
  let from = 0;
  let at = 0;
  let scroller = null;
  let frame = 0;
  let seen = null;
  let applied = { x: 0, y: 0 };
  let drawnAt = performance.now();
  let scrollingFor = 0;
  let drawnPointer = { ...pointer };
  const lean = { x: 0, y: 0 };
  const measures = {};
  // Where the pointer and the scroll stood when the album's place was last worked out.
  let placedFor = '';
  let origin = null;
  const grabbed = centreOfElement(lifted);
  const grab = { x: (grabbed.x - pointer.x) / lifted.offsetWidth, y: (grabbed.y - pointer.y) / lifted.offsetHeight };

  const hold = () => {
    lifted.classList.add('is-carried');
    item?.classList.add('is-carried-place');
    if (!grid) return;
    from = at = [...grid.children].indexOf(item);
    scroller = scrollerOfElement(grid);
  };
  const markOrigin = (standing) => {
    origin?.classList.remove('is-carry-origin');
    origin = standing;
    origin?.classList.add('is-carry-origin');
  };
  // The place it came from stays marked while another stands there: let go on it, nothing has changed.
  const moveTo = (to) => {
    if (to === at) return;
    moveInGrid(grid, item, at, to);
    at = to;
    markOrigin(at === from ? null : grid.children[from]);
  };
  const letGo = () => {
    lifted.classList.remove('is-carried');
    lifted.style.transform = '';
    item?.classList.remove('is-carried-place');
  };
  const isAway = () => Boolean(moved && elsewhere?.follow({ clientX: pointer.x, clientY: pointer.y }));
  const draw = () => {
    const away = isAway();
    const now = performance.now();
    const elapsed = Math.max(1, now - drawnAt);
    const passed = Math.min(50, elapsed) / 1000;
    drawnAt = now;
    if (away) {
      moveTo(from);
    } else if (moved && grid) {
      if (scroller) {
        const { top, bottom } = scroller.getBoundingClientRect();
        const over = Math.min(0, pointer.y - top - ALBUM_CARRY_EDGE_PX) + Math.max(0, pointer.y - bottom + ALBUM_CARRY_EDGE_PX);
        scrollingFor = over ? scrollingFor + passed : 0;
        const past = Math.abs(over) / ALBUM_CARRY_EDGE_PX;
        const speed = Math.min(ALBUM_CARRY_FASTEST, ALBUM_CARRY_SCROLL_SPEED * past * Math.max(1, past) * Math.min(3, 1 + scrollingFor));
        if (over) scroller.scrollTop += Math.sign(over) * Math.max(1, speed * passed);
      }
      // Its place is worked out again only when the pointer or the scroll has moved.
      const standing = `${pointer.x},${pointer.y},${scroller?.scrollTop || 0},${grid.children.length}`;
      if (standing !== placedFor) {
        placedFor = standing;
        moveTo(gridIndexAt(grid, pointer, at, measures));
      }
    }
    // Its place moves with the grid; the album stays where it is seen and goes on from there.
    const place = lifted === item ? centreOfElement(item) : item ? centreOfElement(item.querySelector('[data-album-place]')) : grabbed;
    if (lifted === item) { place.x -= applied.x; place.y -= applied.y; }
    const goal = moved
      ? { x: pointer.x + grab.x * lifted.offsetWidth - place.x, y: pointer.y + grab.y * lifted.offsetHeight - place.y, scale: 1 }
      : { x: 5, y: -6, scale: 1 };
    if (seen) { shift.x = seen.x - place.x; shift.y = seen.y - place.y; }
    // A row stays in its column, and right under the pointer.
    if (lifted === item) goal.x = 0;
    if (away) goal.y = 0;
    // By the time that has passed, so that a slow screen follows as closely as a fast one.
    const pace = still || lifted === item ? 1 : 1 - Math.exp(-elapsed / 45);
    Object.keys(shift).forEach((key) => { shift[key] += (goal[key] - shift[key]) * pace; });
    applied = { ...shift };
    seen = { x: place.x + shift.x, y: place.y + shift.y };
    if (!still) {
      ['x', 'y'].forEach((axis) => {
        const speed = (pointer[axis] - drawnPointer[axis]) / elapsed;
        lean[axis] += (Math.max(-ALBUM_CARRY_LEAN_MOST, Math.min(ALBUM_CARRY_LEAN_MOST, speed * ALBUM_CARRY_LEAN)) - lean[axis]) * (1 - Math.exp(-elapsed / 92));
      });
    }
    drawnPointer = { ...pointer };
    lifted.style.transform = `translate(${shift.x}px, ${shift.y}px)${lifted === item ? ''
      : ` perspective(700px) rotateX(${-lean.y}deg) rotateY(${lean.x}deg) rotate(${2 + lean.x}deg) scale(${shift.scale})`}`;
    frame = scheduleBrowserAnimationFrame(draw);
  };

  const finish = (kept) => {
    if (albumCarry !== carry) return;
    listening.abort();
    cancelBrowserAnimationFrame(frame);
    albumCarry = null;
    document.documentElement.classList.remove('is-carrying');
    const away = isAway();
    const placed = !grid || at !== from;
    if ((!kept || away) && grid) moveTo(from);
    markOrigin(null);
    elsewhere?.end(kept && away);
    const { transform } = lifted.style;
    letGo();
    if (!still) lifted.animate([{ transform }, { transform: 'none' }], { duration: 150, easing: 'ease-out' });
    // The click that ends the hold opens nothing.
    const swallow = (click) => {
      if (Math.hypot(click.clientX - pointer.x, click.clientY - pointer.y) > ALBUM_CARRY_START_PX) return;
      click.preventDefault();
      click.stopImmediatePropagation();
    };
    document.addEventListener('click', swallow, true);
    scheduleBrowserTimeout(() => document.removeEventListener('click', swallow, true), 60);
    onEnd(kept && moved && placed && !away);
  };
  const carry = {
    finish,
    // The same album, now in a grid at another size; it waits there until the pointer moves.
    enter(next) {
      const size = lifted.offsetWidth;
      letGo();
      ({ lifted, item, grid } = next);
      placedFor = '';
      shift.scale = size / lifted.offsetWidth;
      start = { ...pointer };
      moved = false;
      hold();
    },
  };
  albumCarry = carry;
  document.documentElement.classList.add('is-carrying');
  const own = (move) => move.pointerId === event.pointerId;
  document.addEventListener('pointermove', (move) => {
    if (!own(move)) return;
    if (!move.buttons) { finish(true); return; }
    move.stopPropagation();
    Object.assign(pointer, { x: move.clientX, y: move.clientY });
    moved ||= Math.hypot(pointer.x - start.x, pointer.y - start.y) > ALBUM_CARRY_START_PX;
  }, listener);
  document.addEventListener('pointerup', (up) => { if (own(up)) finish(true); }, listener);
  document.addEventListener('pointercancel', (cancel) => { if (own(cancel)) finish(false); }, listener);
  // The browser's own dragging of a cover or of selected text would end this one.
  ['dragstart', 'selectstart'].forEach((name) => document.addEventListener(name, (native) => native.preventDefault(), listener));
  // On the window: a dialog's own Escape, taken at the document, would close the dialog.
  window.addEventListener('keydown', (key) => {
    if (key.key !== 'Escape') return;
    key.preventDefault();
    key.stopImmediatePropagation();
    finish(false);
  }, listener);
  hold();
  draw();
  return carry;
}

// Calls `onHold` once the pointer has rested on its place; a move, a lift or a scroll before that ends the wait.
function waitForHold(event, onHold) {
  const waiting = new AbortController();
  const listener = { capture: true, passive: true, signal: waiting.signal };
  const timer = scheduleBrowserTimeout(() => { waiting.abort(); onHold(); }, ARTIST_TREE_LONG_PRESS_DELAY_MS);
  const stop = () => { clearBrowserTimeout(timer); waiting.abort(); };
  document.addEventListener('pointermove', (move) => {
    if (Math.hypot(move.clientX - event.clientX, move.clientY - event.clientY) > ALBUM_CARRY_START_PX * 2) stop();
  }, listener);
  ['pointerup', 'pointercancel', 'wheel', 'keydown'].forEach((name) => document.addEventListener(name, stop, listener));
}

// A finger that carries an album, or still holds the menu its hold opened, does not scroll the page.
function keepTouchFromScrolling(event) {
  if (event.cancelable && (albumCarry || albumCardLongPressGesture?.opened)) event.preventDefault();
}

// The browser's own dragging of a cover, which a touch screen also starts after a hold, would end the album's.
function keepCoverFromDragging(event) {
  if (event.target.closest?.('.album-card')) event.preventDefault();
}

function holdAlbumsWithTouch(on) {
  const gallery = document.getElementById('albums-scroll');
  if (!gallery || (gallery.dataset.albumTopTouch === '1') === on) return;
  gallery.dataset.albumTopTouch = on ? '1' : '';
  if (on) {
    gallery.addEventListener('touchmove', keepTouchFromScrolling, { passive: false });
    gallery.addEventListener('dragstart', keepCoverFromDragging);
  } else {
    gallery.removeEventListener('touchmove', keepTouchFromScrolling);
    gallery.removeEventListener('dragstart', keepCoverFromDragging);
  }
}

// ---- The small gallery an Album Top is arranged in. Nothing is changed before Save.

let albumTopArranging = null;

function canArrangeAlbumTop() {
  return Boolean(shownAlbumTop()) && !albumTopArranging && savedListAllowed('album-tops', 'manage');
}

function readAlbumTopAlbums(ref, { newer = false } = {}) {
  return requestSavedLists(`/album-tops/${encodeURIComponent(ref)}/albums${newer ? '?newer=1' : ''}`);
}

function arrangedAlbumHtml(album, index) {
  return `<div class="album-arrange-item" role="listitem" tabindex="0" data-arranged-album="${Number(album.id)}" title="${escapeHtml(album.title)}">
    <div class="album-arrange-item__place" data-album-place><div class="album-arrange-item__cover">${buildUtilityAlbumArtbox({ cover_ref: album.cover_ref }, { label: '' })}</div></div>
    <div class="album-arrange-item__text"><span class="album-position" data-album-number>${index + 1}</span><div><b>${escapeHtml(album.title)}</b><small>${
  escapeHtml([album.artist, album.year].filter(Boolean).join(' · '))}</small></div></div></div>`;
}

function openAlbumTopArranging(ref, albums) {
  const gallery = document.getElementById('albums-scroll');
  const bar = document.querySelector('[data-gallery-bar-instance="gallery"]');
  const view = document.createElement('div');
  view.className = 'album-arrange';
  view.innerHTML = `<div class="album-arrange__grid" role="list" aria-label="Reorder albums">${albums.map(arrangedAlbumHtml).join('')}</div>`;
  gallery.after(view);
  const grid = view.firstElementChild;
  const listening = new AbortController();
  const { signal } = listening;
  const order = () => [...grid.children].map((item) => Number(item.dataset.arrangedAlbum));
  const actions = document.createElement('div');
  actions.className = 'album-arrange-actions';
  actions.innerHTML = ButtonComponent.renderButton({ label: 'Cancel' }) + ButtonComponent.renderButton({ label: 'Save', variant: 'primary', disabled: true });
  const [cancel, save] = actions.children;
  const close = () => {
    if (albumTopArranging !== arranging) return;
    albumTopArranging = null;
    listening.abort();
    sized.disconnect();
    albumCarry?.finish(false);
    view.remove();
    actions.remove();
    gallery.classList.remove('is-being-arranged');
    gallery.inert = false;
    bar.classList.remove('is-arranging');
  };
  const changed = () => {
    save.disabled = false;
    save.removeAttribute('aria-disabled');
    if (!actions.isConnected) bar.querySelector('.gallery-bar__actions').append(actions);
  };
  // The gallery keeps its size and scroll under the view; a page that takes its place takes this one's too.
  const sized = new ResizeObserver(() => {
    if (!gallery.offsetHeight) { close(); return; }
    Object.assign(view.style, { top: `${gallery.offsetTop}px`, left: `${gallery.offsetLeft}px`, width: `${gallery.offsetWidth}px`, height: `${gallery.offsetHeight}px` });
  });
  sized.observe(gallery);
  Object.assign(view.style, { top: `${gallery.offsetTop}px`, left: `${gallery.offsetLeft}px`, width: `${gallery.offsetWidth}px`, height: `${gallery.offsetHeight}px` });
  gallery.classList.add('is-being-arranged');
  gallery.inert = true;
  bar.classList.add('is-arranging');
  cancel.addEventListener('click', close, { signal });
  save.addEventListener('click', () => {
    save.disabled = true;
    changeAlbumTop(ref, { album_ids: order() }, { preserveScroll: true }).then(close).catch((error) => {
      save.disabled = false;
      showToast(error.message, 'error', 3200);
    });
  }, { signal });
  document.addEventListener('keydown', (event) => {
    // An arrangement not saved yet is given up by Cancel alone.
    if (event.key === 'Escape' && save.disabled && !event.defaultPrevented && document.getElementById('app-form-modal')?.hidden !== false) close();
  }, { signal });
  const carried = (item) => ({ item, grid, lifted: item.querySelector('.album-arrange-item__cover') });
  view.addEventListener('pointerdown', (event) => {
    const item = event.target.closest('[data-arranged-album]');
    if (!item || event.button !== 0 || !event.isPrimary || albumCarry) return;
    const lift = () => carryAlbum(event, { ...carried(item), onEnd: (moved) => { if (moved) changed(); } });
    // A finger scrolls the gallery unless it rests on an album first.
    if (event.pointerType === 'touch') waitForHold(event, lift);
    else lift();
  }, { signal });
  view.addEventListener('touchmove', keepTouchFromScrolling, { passive: false, signal });
  view.addEventListener('contextmenu', (event) => event.preventDefault(), { signal });
  grid.addEventListener('keydown', (event) => {
    const item = event.target.closest('[data-arranged-album]');
    if (item && moveInGridByKey(event, grid, item)) changed();
  }, { signal });
  const arranging = {
    ref, close, changed, carried, view,
    item: (id) => grid.querySelector(`[data-arranged-album="${Number(id)}"]`),
    showActions() { bar.querySelector('.gallery-bar__actions').append(actions); },
  };
  albumTopArranging = arranging;
  return arranging;
}

// An album held in the gallery lifts; the small gallery opens around it with its own place at the pointer's height.
async function liftAlbumOfTop(event, card, album) {
  const { ref } = shownAlbumTop();
  let arranging = null;
  const carry = carryAlbum(event, {
    lifted: card.querySelector('.album-card__artbox-trigger'),
    onEnd(moved) {
      card.classList.remove('is-carried-place');
      if (moved) arranging?.changed();
      else arranging?.close();
    },
  });
  card.classList.add('is-carried-place');
  let albums;
  try { ({ albums } = await readAlbumTopAlbums(ref)); } catch (error) {
    carry.finish(false);
    showToast(error.message, 'error', 3200);
    return;
  }
  if (albumCarry !== carry || shownAlbumTop()?.ref !== ref) return;
  arranging = openAlbumTopArranging(ref, albums);
  const item = arranging.item(album.album_id);
  if (!item) { carry.finish(false); return; }
  const { view } = arranging;
  view.scrollTop = item.offsetTop + item.offsetWidth / 2 - (event.clientY - view.getBoundingClientRect().top);
  carry.enter(arranging.carried(item));
}

function albumOfTopCard(card) {
  const key = card?.querySelector('[data-open-tracklist="1"][data-album-key]')?.getAttribute('data-album-key');
  return key ? resolveGalleryCardAlbum(key) : null;
}

function beginAlbumOfTopHold(event) {
  if ((event.pointerType === 'touch' && hasAlbumCardContextMenu()) || event.button !== 0 || !event.isPrimary || albumCarry) return;
  const card = event.target.closest?.('#albums-scroll .album-card');
  if (!card || event.target.closest('.rating-row') || !canArrangeAlbumTop()) return;
  waitForHold(event, () => {
    const album = albumOfTopCard(card);
    if (album && card.isConnected && canArrangeAlbumTop()) void liftAlbumOfTop(event, card, album);
  });
}

// On a touch screen with the album's menu a hold opens that menu; moving on from there lifts the album instead.
function liftAlbumFromMenu(event) {
  const card = event.target.closest?.('#albums-scroll .album-card');
  const album = canArrangeAlbumTop() ? albumOfTopCard(card) : null;
  if (!album) return false;
  hideAlbumCardContextMenu();
  void liftAlbumOfTop(event, card, album);
  return true;
}
