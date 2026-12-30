// The Edits Queue's filter (musicbrainz-corrections.js owns the queue): the search box's filter button and its menu, by
// what became of a change and by section. The server lists, counts and decides what is chosen; "Selected" alone is the
// page's own. The button, the menu and its options are Problematic Files' (utility-list-builders.js).
const EDITS_QUEUE_CHOICES = Object.freeze({ pending: 'Approval needed', to_write: 'To be written', applied: 'Applied',
  written: 'Written', undone: 'Undone', failed: 'Couldn\u2019t be written' });
const EDITS_QUEUE_COUNTING_TEXT = 'The changes are still being counted. The filter is ready in a moment.';

const editsQueueFilterOn = () => editsQueue.filter.states.length > 0 || editsQueue.filter.kinds.length > 0;
// Whether the queue lists only a part of itself: what a search finds, or what the filter holds.
const editsQueueNarrowed = () => Boolean(editsQueue.query) || editsQueueFilterOn();
// What the listed changes are asked with: an answer to anything else is not shown.
const editsQueueAskedWith = () => JSON.stringify([editsQueue.query, editsQueue.filter.states, editsQueue.filter.kinds]);
const editsQueueShowsToBeWritten = () => editsQueue.filter.states.join() === 'to_write' && !editsQueue.filter.kinds.length;

// The filter as the server takes it: the stored states of the choices, those of them listed also after they left the
// queue (Write to files still writes them), and the kinds. Null without one.
function editsQueueFilterBody() {
  if (!editsQueueFilterOn()) return null;
  const chosen = (editsQueue.choices || []).filter(({ key }) => editsQueue.filter.states.includes(key));
  const all = (name) => [...new Set(chosen.flatMap((choice) => choice[name]))];
  return { states: all('states'), left: all('left'), kinds: [...editsQueue.filter.kinds] };
}

const editsQueueFilterParam = () => Object.entries(editsQueueFilterBody() || {})
  .filter(([, names]) => names.length).map(([name, names]) => `&${name}=${encodeURIComponent(names.join(','))}`).join('');

// Whether Write to files writes the automatic changes too ("Write in tags"), as the choice of what it writes says.
const editsQueueWritesAutomatic = () => (editsQueue.choices || [])
  .some(({ key, states: held }) => key === 'to_write' && held.includes('state_applied'));

// Whether a change decided just now is still one of the filter's.
function editsQueueFilterKeeps(state, toWrite = false) {
  const { states } = editsQueue.filter;
  const found = { pending: ['pending'], approved: ['to_write'], undone: ['undone'],
    applied: ['applied', ...(editsQueueWritesAutomatic() || toWrite === true ? ['to_write'] : [])] }[state] || [];
  return !states.length || found.some((key) => states.includes(key));
}

// An Edit Tags save still on this device is applied in the app and waits to be written.
const editsQueueFilterTakesUnsaved = (row, { states, kinds } = editsQueue.filter) => (!kinds.length || kinds.includes(row.kind))
  && (!states.length || states.includes('to_write') || states.includes('applied'));

// The rows a list shows: all it holds, or with "Selected" the selected ones.
const editsQueueOnlySelected = (rows) => (editsQueue.onlySelected ? rows.filter((row) => editsQueue.selected.has(row.id)) : rows);

const editsQueueSelectedCount = () => editsQueueSelectedRows().length + editsQueueRestChanges(editsQueueSelectedRests());

// With "Selected", the kinds holding a selected change, each with how many. The flat list's own page has no kinds.
function keepEditsQueueSelectedKinds() {
  if (!editsQueue.onlySelected || editsQueueFlatPage()) return;
  const rests = editsQueueSelectedRests();
  editsQueue.kinds = editsQueue.kinds.map((group) => ({ ...group, albums: null,
    rows: editsQueueOnlySelected(editsQueueShownRows(editsQueueKindRows(group))).flatMap((row) => row.members).length
      + editsQueueRestChanges(rests.filter((rest) => rest.kind === group.kind)) })).filter((group) => group.rows);
}

// "Selected" ends with the selection.
function settleEditsQueueOnlySelected() {
  if (!editsQueue.onlySelected || !editsQueue.kinds) return;
  if (!editsQueue.selected.size) editsQueue.onlySelected = false;
  mergeEditsQueueKinds();
}

// How many changes each choice shows, with what is chosen in the other part of the menu.
function editsQueueFilterCounts() {
  const { states, kinds } = editsQueue.filter;
  const choices = editsQueue.choices || [];
  const unsaved = editsQueueUnsavedRows(editsQueueUnsavedSaves());
  const count = (chosen, wanted) => {
    const picked = choices.filter(({ key }) => chosen.includes(key));
    const held = new Set(picked.flatMap((choice) => choice.states));
    const left = new Set(picked.flatMap((choice) => choice.left));
    return (editsQueue.filterCounts || []).reduce((sum, row) => (
      // A change undone while it waited left the queue: only "Undone" shows it.
      (wanted.length && !wanted.includes(row.kind)) || (chosen.length ? !held.has(row.state) : row.state === 'state_undone_waited') ? sum
        : sum + row.rows + (left.has(row.state) ? row.left_rows : 0)), 0)
      + unsaved.filter((row) => editsQueueFilterTakesUnsaved(row, { states: chosen, kinds: wanted })).length;
  };
  // A kind whose changes all left the queue is offered while a chosen state still lists those.
  const chosenLeft = new Set(choices.filter(({ key }) => states.includes(key)).flatMap((choice) => choice.left));
  const listed = [...new Set([...(editsQueue.filterCounts || [])
    .filter((row) => row.rows || (row.left_rows && chosenLeft.has(row.state))).map((row) => row.kind),
    ...unsaved.map((row) => row.kind), ...kinds])];
  return { states: choices.filter(({ key }) => EDITS_QUEUE_CHOICES[key]).map(({ key }) => [key, EDITS_QUEUE_CHOICES[key], count([key], kinds)]),
    kinds: listed.map((kind) => [kind, MUSICBRAINZ_CORRECTION_KINDS[kind] || kind, count(states, [kind])]) };
}

function editsQueueFilterParts() {
  const box = editsQueue.searchBox;
  return { button: box?.querySelector?.('[data-edits-queue-filter-toggle]') || null, menu: box?.querySelector?.('[data-edits-queue-filter-menu]') || null };
}

function buildEditsQueueFilterMenuHtml(counts) {
  const part = (name, title, options) => `<div role="group" aria-label="${title}">
    <div class="utility-problem-filter-heading" aria-hidden="true">${title}</div>${options.map(([value, label]) => (
    buildUtilityFilterOptionHtml({ attribute: `data-edits-queue-filter-${name}`, value, label, counted: true }))).join('')}</div>`;
  return part('state', 'State', [...counts.states, ['selected', 'Selected']]) + (counts.kinds.length ? part('kind', 'Sections', counts.kinds) : '');
}

// The button and its menu as they are now. The options are built only when they are others: a pick marks them and
// says the new numbers in place, so the picked one keeps its place and the focus.
function renderEditsQueueFilter() {
  const { button, menu } = editsQueueFilterParts();
  if (!button || !menu) return;
  const open = !menu.hidden;
  button.setAttribute('data-indicator', editsQueueFilterOn() || editsQueue.onlySelected ? 'dot' : 'none');
  button.setAttribute('aria-expanded', String(open));
  if (!open) {
    if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(menu);
    return;
  }
  const counts = editsQueue.filterCounts ? editsQueueFilterCounts() : null;
  const drawn = counts ? JSON.stringify([...counts.states, ...counts.kinds].map(([value]) => value)) : editsQueue.filterNote;
  if (menu.dataset.drawn !== drawn) {
    menu.dataset.drawn = drawn;
    menu.innerHTML = `<div class="trigger-anchor-scroll">${counts ? buildEditsQueueFilterMenuHtml(counts)
      : `<div class="utility-problem-filter-empty" role="status">${escapeHtml(editsQueue.filterNote)}</div>`}</div>`;
  }
  if (counts) {
    const numbers = new Map([...counts.states.map(([value, , count]) => [`state:${value}`, count]), ['state:selected', editsQueueSelectedCount()],
      ...counts.kinds.map(([value, , count]) => [`kind:${value}`, count])]);
    ['state', 'kind'].forEach((name) => menu.querySelectorAll(`[data-edits-queue-filter-${name}]`).forEach((option) => {
      const value = option.getAttribute(`data-edits-queue-filter-${name}`);
      const count = numbers.get(`${name}:${value}`) || 0;
      const picked = value === 'selected' ? editsQueue.onlySelected : editsQueue.filter[`${name}s`].includes(value);
      option.querySelector('.utility-problem-filter-count').textContent = count.toLocaleString('en-US');
      option.disabled = value === 'selected' && !count;
      markUtilityFilterOption(option, picked);
    }));
  }
  if (typeof activateTriggerSurface === 'function') activateTriggerSurface(menu, () => closeEditsQueueFilter());
  if (typeof syncTriggerAnchor === 'function') syncTriggerAnchor(menu, button);
}

// Whether there was an open menu to close.
function closeEditsQueueFilter({ focus = false } = {}) {
  const { button, menu } = editsQueueFilterParts();
  if (!menu || menu.hidden) return false;
  menu.hidden = true;
  renderEditsQueueFilter();
  if (focus) button.focus();
  return true;
}

async function openEditsQueueFilter() {
  const { menu } = editsQueueFilterParts();
  if (!menu) return;
  menu.hidden = false;
  editsQueue.filterNote = EDITS_QUEUE_LOADING_TEXT;
  renderEditsQueueFilter();
  // Read as it opens: the numbers follow every decision and every run.
  const answer = await readEditsQueueJson('/api/musicbrainz/corrections/edits/filter').catch(() => null);
  if (!answer) editsQueue.filterNote = 'The filter could not be loaded. Try again shortly.';
  else if (!answer.ready) editsQueue.filterNote = EDITS_QUEUE_COUNTING_TEXT;
  else editsQueue.choices = answer.choices;
  editsQueue.filterCounts = answer?.ready ? answer.counts : null;
  renderEditsQueueFilter();
}

// The box is taken out and put back with each full draw of the queue: an open menu keeps its place and the focus.
function holdEditsQueueFilter() {
  const { menu } = editsQueueFilterParts();
  if (!menu || menu.hidden || !editsQueue.searchBox.isConnected) return () => closeEditsQueueFilter();
  const focused = editsQueue.searchBox.contains(document.activeElement) ? document.activeElement : null;
  const top = menu.querySelector('.trigger-anchor-scroll')?.scrollTop || 0;
  return () => {
    renderEditsQueueFilter();
    const scroller = menu.querySelector('.trigger-anchor-scroll');
    if (scroller) scroller.scrollTop = top;
    if (document.activeElement !== focused) focused?.focus({ preventScroll: true });
  };
}

function setEditsQueueFilter(filter) {
  editsQueue.filter = { states: [], kinds: [], ...filter };
  renderEditsQueueFilter();
  return readEditsQueueNarrowed();
}

function pickEditsQueueFilter(name, value) {
  if (value === 'selected') {
    editsQueue.onlySelected = !editsQueue.onlySelected && editsQueue.selected.size > 0;
    mergeEditsQueueKinds();
    renderUtilityEditsQueue();
    renderEditsQueueFilter();
    return null;
  }
  const chosen = editsQueue.filter[name];
  return setEditsQueueFilter({ ...editsQueue.filter,
    [name]: chosen.includes(value) ? chosen.filter((entry) => entry !== value) : [...chosen, value] });
}

// Clear filter: of "Selected" alone, the queue is as it was and stays selected.
function clearEditsQueueFilter() {
  editsQueue.onlySelected = false;
  if (editsQueueFilterOn()) return setEditsQueueFilter({});
  mergeEditsQueueKinds();
  renderUtilityEditsQueue();
  renderEditsQueueFilter();
  return null;
}

// What the filter shows, over the list, with its end.
function buildEditsQueueFilteredHtml() {
  if (!editsQueueFilterOn() && !editsQueue.onlySelected) return '';
  const { states, kinds } = editsQueue.filter;
  const names = [...(editsQueue.onlySelected ? ['Selected'] : []), ...states.map((key) => EDITS_QUEUE_CHOICES[key]),
    ...(kinds.length > 2 ? [`${kinds.length} sections`] : kinds.map((kind) => MUSICBRAINZ_CORRECTION_KINDS[kind] || kind))];
  const count = editsQueue.onlySelected ? editsQueueSelectedCount() : (editsQueue.kinds || []).reduce((sum, group) => sum + group.rows, 0);
  const unsaved = states.includes('to_write') && !editsQueue.onlySelected
    ? editsQueueDeviceRows().length : 0;
  return `<div data-edits-queue-filtered>${buildOnPageAlertHtml({ severity: 'info', role: 'status', flat: true, className: 'on-page-alert--compact',
    title: names.join(' \u00b7 '), message: `${count.toLocaleString('en-US')} change${count === 1 ? '' : 's'}.${unsaved
      ? ` ${unsaved === 1 ? '1 is an Edit Tags change' : `${unsaved} are Edit Tags changes`} not saved yet and kept on this device: Write to files sends ${unsaved === 1 ? 'it' : 'them'} again.` : ''}`,
    actionsPlacement: 'inline', actionsHtml: ButtonComponent.renderButton({ label: 'Clear filter', size: 'small',
      attributes: { 'data-edits-queue-filter-clear': '1' } }) })}</div>`;
}

// Beside Write to files: the queue shows only what it would write, and all of it again.
function buildEditsQueueToBeWrittenHtml() {
  const on = editsQueueShowsToBeWritten();
  const label = on ? 'Show all changes' : 'Show only the changes to be written';
  return ButtonComponent.renderActionButton({ ariaLabel: label, title: label, icon: on ? 'close' : 'filter', size: 'small', presentation: 'bare',
    disabled: !editsQueue.statesReady, attributes: { 'data-edits-queue-to-be-written': '1' } });
}

// Kept as one node, as the search box is: a draw of the queue puts it back, and only another state of it is built.
const editsQueueToBeWritten = { html: '', node: null };

function updateEditsQueueToBeWritten() {
  const html = buildEditsQueueToBeWrittenHtml();
  if (html !== editsQueueToBeWritten.html) {
    const node = editsQueueElement(html);
    editsQueueToBeWritten.node?.replaceWith(node);
    Object.assign(editsQueueToBeWritten, { html, node });
  }
  return editsQueueToBeWritten.node;
}

function handleEditsQueueFilterKeydown(event) {
  const { button, menu } = editsQueueFilterParts();
  if (state.utility.activeTab !== 'edits-queue' || !menu || !(button.contains(event.target) || menu.contains(event.target))) return false;
  if (event.key === 'Escape' && !menu.hidden) {
    event.preventDefault();
    event.stopPropagation?.();
    if (!event.repeat && !event.isComposing) closeEditsQueueFilter({ focus: true });
    return true;
  }
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return false;
  event.preventDefault();
  if (menu.hidden) void openEditsQueueFilter();
  focusUtilityFilterOption([...menu.querySelectorAll('.utility-problem-filter-option:not(:disabled)')], event);
  return true;
}

const EDITS_QUEUE_FILTER_ACTIONS = [
  ['[data-edits-queue-filter-toggle]', () => { if (!closeEditsQueueFilter()) void openEditsQueueFilter(); }],
  ['[data-edits-queue-filter-state]', (node) => { if (!node.disabled) void pickEditsQueueFilter('states', node.getAttribute('data-edits-queue-filter-state')); }],
  ['[data-edits-queue-filter-kind]', (node) => { void pickEditsQueueFilter('kinds', node.getAttribute('data-edits-queue-filter-kind')); }],
  ['[data-edits-queue-filter-clear]', () => { void clearEditsQueueFilter(); }],
  ['[data-edits-queue-to-be-written]', (node) => {
    if (!node.disabled) void setEditsQueueFilter(editsQueueShowsToBeWritten() ? {} : { states: ['to_write'] });
  }],
];
