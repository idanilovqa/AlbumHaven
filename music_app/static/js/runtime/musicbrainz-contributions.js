// Add to MusicBrainz and Fix in MusicBrainz (Delivery 8): the MusicBrainz editor's list, the review of one edit with its
// evidence, and MusicBrainz's own page, opened in a new tab. The user submits there; nothing here submits.
const CONTRIBUTION_ACTION = 'library.musicbrainz_contributions.manage';
// [name, what is asked for, the button that does it].
const CONTRIBUTION_KINDS = Object.freeze({
  add_release: ['Album missing', 'MusicBrainz has no info on this album.', 'Add to MusicBrainz'],
  add_edition: ['Edition missing', 'MusicBrainz has this album, but not this edition of it.', 'Add to MusicBrainz'],
  add_artist: ['Artist missing', 'MusicBrainz has no info on this artist.', 'Add to MusicBrainz'],
  tracklist: ['Track titles differ', 'Another source proves other track titles than MusicBrainz has.', 'Fix in MusicBrainz'],
  track_lengths: ['Track lengths', 'Lengths are missing on MusicBrainz, or differ from the files here.', 'Fix in MusicBrainz'],
  credits: ['Artist name differs', 'The artist credit on MusicBrainz differs.', 'Fix in MusicBrainz'],
  release_details: ['Release details missing', 'MusicBrainz lacks details of this release.', 'Fix in MusicBrainz'],
  release_type: ['Album type', 'MusicBrainz has no type for this album, or another one.', 'Fix in MusicBrainz'],
  release_facts: ['Album facts missing', 'Web pages give facts MusicBrainz lacks.', 'Fix in MusicBrainz'],
  artist_link: ['Discogs link missing', 'MusicBrainz does not link this artist to Discogs.', 'Fix in MusicBrainz'],
  aliases: ['Aliases missing', 'MusicBrainz lacks names this artist is known by.', 'Fix in MusicBrainz'],
  memberships: ['Members missing', 'MusicBrainz may lack members of this group.', 'Fix in MusicBrainz'],
  artist_facts: ['Artist facts missing', 'Web pages give facts MusicBrainz lacks.', 'Fix in MusicBrainz'],
  recording_work: ['Songs without a work', 'This recording is not linked to its song.', 'Fix in MusicBrainz'],
  duplicate_recordings: ['Possible duplicates', 'One recording may be entered twice.', 'Fix in MusicBrainz'],
  series_albums: ['Series not full', 'The series on MusicBrainz lacks albums that its own list has.', 'Add to MusicBrainz'],
  discogs_missing: ['Discogs: missing', 'Discogs has no release that matches this album.', 'Open Discogs'],
  discogs_facts: ['Discogs: facts', 'Discogs lacks facts about this release.', 'Open Discogs'],
});
// A membership MusicBrainz lacks is opened from its entry in Problematic Files, by "<band>:<member>" (their Discogs
// ids). It is no row of the list, so it has no kind to pick there and nothing is stored of what was done with it.
const CONTRIBUTION_RELATIONSHIP = 'artist_relationship';
const CONTRIBUTION_RELATIONSHIP_WORDS = Object.freeze(['MBID: Missing relationship', 'MusicBrainz does not relate this member to the band.', 'Add to MusicBrainz']);
const CONTRIBUTION_VIEWS = Object.freeze([['open', 'To do'], ['submitted', 'Submitted'], ['applied', 'Applied']]);
const CONTRIBUTION_EMPTY = { open: 'Nothing to add or fix.', submitted: 'Nothing waits for MusicBrainz.',
  applied: 'Nothing you submitted has reached MusicBrainz yet.' };
const CONTRIBUTION_STATES = { prepared: 'Prepared', opened: 'Opened' };
const contributions = { view: 'open', kinds: [], items: [], next: null, counts: null, mostCounted: 1000, loading: false, failed: '', load: 0, filling: null,
  // `about`: the rows of one album or artist, shown in place of the list, and `asked` how reading them stands;
  // `review`: the row whose review is open.
  about: null, asked: null, review: null, footer: false, searched: '' };
// The shortest text that narrows the list, as the server's SEARCH_FROM.
const CONTRIBUTION_SEARCH_FROM = 2;
const CONTRIBUTION_SEARCH_EMPTY = 'Nothing here matches the search.';

const contributionKind = (item) => (item.kind === CONTRIBUTION_RELATIONSHIP ? CONTRIBUTION_RELATIONSHIP_WORDS
  : CONTRIBUTION_KINDS[item.kind] || [item.kind, '', 'Open']);

// Problematic Files opens one album's or artist's own contributions, or one missing relationship; nothing else does.
// `by` is the route's name for it.
function contributionButton(by, value, label = 'Add to or fix in MusicBrainz') {
  if (!value || !window.AlbumHavenCapabilities?.allows?.(CONTRIBUTION_ACTION)) return null;
  return { label, attributes: { 'data-contribute': by, 'data-contribute-value': value } };
}

function buildContributionButtonHtml(by, value, label) {
  const button = contributionButton(by, value, label);
  return button ? ButtonComponent.renderButton({ ...button, size: 'small' }) : '';
}

async function readContributions(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { Accept: 'application/json', ...(options.headers || {}) } });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer?.detail || 'The MusicBrainz editor is unavailable. Try again shortly.');
  return answer;
}

function saveContributionState(id, state, fields, returnKey) {
  return readContributions(`/api/contributions/${encodeURIComponent(id)}/state`, { method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ state, ...(fields ? { fields } : {}), ...(returnKey ? { return_key: returnKey } : {}) }) });
}

// MusicBrainz's release editor sends the browser back with the new release's MBID (its documented redirect_uri).
// The address holds a key made for this one opening. Only a page served over http(s) has an address to return to.
function contributionReturn(item) {
  if (item.draft.mode !== 'form' || item.draft.form.method !== 'post' || !/^https?:$/.test(window.location?.protocol || '')) return null;
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
  const key = `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  return { key, address: `${window.location.origin}/api/contributions/${encodeURIComponent(item.id)}/returned/${key}` };
}

// --- The list (Settings, MusicBrainz editor) --------------------------------------------------------------------------

// What the shared search box's filter button offers here: the kinds of problem that have rows, and those picked, by
// name. None picked shows every kind.
function contributionKindFilter() {
  const name = (kind) => CONTRIBUTION_KINDS[kind][0];
  return { options: Object.keys(CONTRIBUTION_KINDS).filter((kind) => contributions.counts?.[kind] || contributions.kinds.includes(kind)).map(name),
    selected: contributions.kinds.map(name), title: 'Filter by kind of problem' };
}

// A kind picked in that filter, or put back, by its name.
function toggleContributionKind(name) {
  const kind = Object.keys(CONTRIBUTION_KINDS).find((key) => CONTRIBUTION_KINDS[key][0] === name);
  if (!kind) return null;
  return chooseContributionList({ kinds: contributions.kinds.includes(kind) ? contributions.kinds.filter((key) => key !== kind)
    : [...contributions.kinds, kind] });
}

// The Edits Queue's row buttons: "Add" or "Fix" opens the review, named in full for a screen reader.
function buildContributionRowActionsHtml(item) {
  const button = (label, action, more = {}) => ButtonComponent.renderButton({ label, size: 'small', ...more,
    attributes: { [`data-contribution-${action}`]: item.id } });
  if (item.view === 'applied') return '';
  if (item.view === 'submitted') return `${item.returned_mbid ? button('Open release', 'release') : ''}${button('Not submitted', 'reset')}`;
  const full = contributionKind(item)[2];
  return `${button(full.endsWith('MusicBrainz') ? full.split(' ')[0] : full, 'review', { variant: 'tonal', ariaLabel: full })}${
    item.state === 'opened' ? button('I submitted it', 'submitted') : ''}`;
}

// The album's lookup reads this library's MusicBrainz service, which may be a copy an hour behind.
const CONTRIBUTION_MADE_NOTE = 'An album is matched to its new release here once this library\u2019s MusicBrainz source has it, which can take over an hour.';

// The kind of problem, as the app's red problem label.
const contributionLabelHtml = (item) => buildAlertLabelHtml({ severity: 'error', message: contributionKind(item)[0] });

function contributionTableRow(item) {
  const state = item.view === 'submitted' ? (item.returned_mbid ? 'Created on MusicBrainz' : 'Waiting for MusicBrainz')
    : CONTRIBUTION_STATES[item.view === 'open' ? item.state : ''];
  return { key: String(item.id), cells: {
    title: `${escapeHtml(item.title || '')}${state ? ` ${buildStatusBadgeHtml({ label: state, size: 'compact' })}` : ''}`,
    artist: escapeHtml(item.artist || ''),
    kind: contributionLabelHtml(item),
    actions: `<span class="edits-queue-row-actions">${buildContributionRowActionsHtml(item)}</span>`,
  } };
}

const CONTRIBUTION_TABLE = Object.freeze({ ariaLabel: 'What this library could contribute', headers: 'visible', frame: 'outline', mobile: 'stack',
  columns: 'minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, .8fr) minmax(250px, auto)',
  columnsConfig: [{ key: 'title', label: 'Title' }, { key: 'artist', label: 'Artist' }, { key: 'kind', label: 'What' },
    { key: 'actions', label: 'Actions', header: 'screen-reader', action: true }] });

function buildContributionTableHtml(id, items) {
  return buildCompactDataTable({ ...CONTRIBUTION_TABLE, id, rows: items.map(contributionTableRow) });
}

// The paged list mounts only the rows near the screen and reads its next page as its end comes near: the shared
// virtualized list of Problematic Files and the Edits Queue. Without it every row is written and no page follows.
let contributionList = null;

function mountContributionList(detail) {
  contributionList?.dispose();
  contributionList = null;
  const api = typeof window === 'undefined' ? null : window.ProblematicFilesVirtualList;
  const body = contributions.about || contributions.review ? null : detail.querySelector?.('#contributions .compact-data-table-body');
  if (!api || !body) return;
  const renderRow = (item) => buildCompactDataTableRowsHtml({ ...CONTRIBUTION_TABLE, id: 'contributions', rows: [contributionTableRow(item)] });
  // The list's stride is a row's height in this layout, measured after another row as every row but the first is.
  const probe = renderRow(contributions.items[0]);
  body.insertAdjacentHTML('beforeend', probe + probe);
  const probes = [...body.children];
  const rowStride = probes[1]?.getBoundingClientRect().height || undefined;
  probes.forEach((node) => node.remove());
  contributionList = api.create({ list: body, rowStride, renderRow, rowVersion: (item) => JSON.stringify(item),
    // A page that could not be read waits for "Try again".
    onNearEnd: () => { if (!contributions.failed) void loadContributionPage({ more: true }); } });
  contributionList.body = body;
  renderContributionRows();
}

function renderContributionRows() {
  contributionList.render(contributions.items.map((item) => ({ ...item, key: String(item.id) })), '',
    { footer: contributions.loading ? 'Loading…' : '' });
}

// The list on screen takes the rows as they are now and keeps its place. False where it is not on screen, or cannot
// say what there is to say: then the tab is drawn again.
function updateContributionRows() {
  if (!contributionList?.body.isConnected || contributions.review || contributions.about || contributions.failed || !contributions.items.length) return false;
  renderContributionRows();
  return true;
}

function buildContributionListHtml() {
  const { view, filling, about } = contributions;
  const { loading, failed } = about ? contributions.asked : contributions;
  const items = about || contributions.items;
  const next = about ? null : contributions.next;
  const paged = !about && typeof window !== 'undefined' && window.ProblematicFilesVirtualList;
  const body = items.length ? buildContributionTableHtml('contributions', paged ? [] : items)
    : failed ? '' : `<div class="utility-empty-state">${loading || (!about && !contributions.counts) ? 'Loading…'
      : about ? 'Nothing to add or fix on MusicBrainz here.' : contributions.searched ? CONTRIBUTION_SEARCH_EMPTY : CONTRIBUTION_EMPTY[view]}</div>`;
  return `<div class="contributions">
    <div class="contributions__bar">${buildUtilitySectionHeading('MusicBrainz editor')}</div>
    <p class="utility-detail-meta">Album Haven prepares an edit and opens MusicBrainz. You check it and submit it there, with your own account.</p>
    ${about ? `<div>${ButtonComponent.renderButton({ label: 'Show everything', size: 'small', attributes: { 'data-contributions-all': '1' } })}</div>`
    : buildInPageTabsHtml({ id: 'contribution-views', label: 'MusicBrainz editor lists', selectedKey: view,
      tabs: CONTRIBUTION_VIEWS.map(([key, label]) => ({ key, label })) })}
    ${filling ? buildOnPageAlertHtml({ severity: 'info',
    message: `Still listing what this library can contribute: ${Number(filling.done).toLocaleString('en-US')} of ${Number(filling.total).toLocaleString('en-US')} checked. The list grows until it is done.` }) : ''}
    <div id="contribution-list" role="tabpanel" aria-labelledby="contribution-views-${view}">
      ${failed ? buildOnPageAlertHtml({ severity: 'error', message: failed,
    actionsHtml: ButtonComponent.renderButton({ label: 'Try again', size: 'small', attributes: { 'data-contributions-retry': '1' } }) }) : ''}
      ${body}
      ${items.some((item) => item.view === 'submitted') ? `<p class="utility-detail-meta">${CONTRIBUTION_MADE_NOTE}</p>` : ''}
      ${next && loading && !failed && !paged ? '<div class="utility-detail-meta contributions__more" role="status">Loading…</div>' : ''}
    </div>
  </div>`;
}

function renderUtilityContributions() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail) return;
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'MusicBrainz editor';
  els.list.innerHTML = '';
  // The search box's own filter button lists the kinds; beside one album's rows or a review there is nothing to pick.
  if (typeof renderProblemFilterControls === 'function') {
    renderProblemFilterControls(els, contributions.review || contributions.about ? { options: [], selected: [] } : contributionKindFilter());
  }
  syncContributionFooter();
  if (contributions.review) {
    mountContributionList(els.detail);
    els.detail.innerHTML = buildContributionReviewViewHtml();
    return;
  }
  const focused = els.detail.contains?.(document.activeElement) ? document.activeElement.id : '';
  els.detail.innerHTML = buildContributionListHtml();
  mountInPageTabs(els.detail.querySelector?.('#contribution-views'), { onSelect: (view) => { void chooseContributionList({ view }); } });
  if (contributions.items.length) mountContributionList(els.detail);
  if (focused) document.getElementById(focused)?.focus?.({ preventScroll: true });
}

function renderOpenContributions() {
  if (state.utility.activeTab !== 'contributions') return;
  renderUtilityContributions();
  // On a phone the page's own header names what is shown.
  if (typeof syncMobileUtilityContext === 'function') syncMobileUtilityContext();
}

// The first page of the shown view and kind, or with `more` the page after the last row shown.
// What the shared search box narrows the list to: its text, and the kinds whose names hold it (the names live here).
function contributionSearch() {
  const text = String(state.utility.contributionsSearchQuery || '').trim().replace(/\s+/g, ' ');
  if (text.length < CONTRIBUTION_SEARCH_FROM) return { text: '', kinds: [] };
  const typed = text.toLocaleLowerCase();
  return { text, kinds: Object.keys(CONTRIBUTION_KINDS).filter((kind) => CONTRIBUTION_KINDS[kind][0].toLocaleLowerCase().includes(typed)) };
}

// The search box changed: the list is read again from its start, once per different search.
function searchContributions() {
  const { text, kinds } = contributionSearch();
  const searched = text && `${text}\n${kinds}`;
  if (searched === contributions.searched) return null;
  Object.assign(contributions, { searched, items: [], next: null, about: null });
  return loadContributionPage();
}

async function loadContributionPage({ more = false } = {}) {
  if (more && (contributions.loading || !contributions.next)) return;
  const load = ++contributions.load;
  const query = new URLSearchParams({ view: contributions.view });
  if (contributions.kinds.length) query.set('kind', contributions.kinds.join(','));
  const search = contributionSearch();
  if (search.text) query.set('q', search.text);
  if (search.kinds.length) query.set('q_kinds', search.kinds.join(','));
  if (more) {
    query.set('after_title', contributions.next.title);
    query.set('after_id', contributions.next.id);
  }
  contributions.loading = true;
  contributions.failed = '';
  if (!more || !updateContributionRows()) renderOpenContributions();
  try {
    const page = await readContributions(`/api/contributions?${query}`);
    // Another view or kind was chosen since.
    if (load !== contributions.load) return;
    contributions.searched = search.text && `${search.text}\n${search.kinds}`;
    contributions.items = more ? [...contributions.items, ...page.items] : page.items;
    contributions.next = page.next;
    if (page.counts) contributions.counts = page.counts;
    if (!more) contributions.filling = page.filling || null;
    contributions.mostCounted = page.most_counted;
  } catch (error) {
    if (load !== contributions.load) return;
    contributions.failed = error.message;
  }
  contributions.loading = false;
  // A review or one album's rows shown meanwhile stay as they are, with what the user typed.
  if (!contributions.review && !contributions.about && !(more && updateContributionRows())) renderOpenContributions();
}

function loadUtilityContributions() {
  return loadContributionPage();
}

function chooseContributionList(change) {
  if (!contributions.about && Object.entries(change).every(([key, value]) => String(contributions[key]) === String(value))) return null;
  Object.assign(contributions, change, { items: [], next: null, about: null }, change.view ? { kinds: [], counts: null } : {});
  return loadContributionPage();
}

// A row whose view no longer is the one shown leaves it; its kind's count follows.
function applyContributionState(item) {
  const beside = contributions.about?.findIndex((row) => row.id === item.id) ?? -1;
  if (beside >= 0) contributions.about[beside] = item;
  const index = contributions.items.findIndex((row) => row.id === item.id);
  if (index < 0) {
    if (beside >= 0) renderOpenContributions();
    return;
  }
  if (item.view === contributions.view) contributions.items[index] = item;
  else {
    contributions.items.splice(index, 1);
    const count = contributions.counts?.[item.kind];
    if (count && count <= contributions.mostCounted) contributions.counts[item.kind] = count - 1;
  }
  // The last of its kind leaves the filter too.
  if (!contributions.counts?.[item.kind] || !updateContributionRows()) renderOpenContributions();
}

async function changeContributionState(id, next, fields, returnKey) {
  try {
    const item = await saveContributionState(id, next, fields, returnKey);
    applyContributionState(item);
    if (next === 'submitted') showToast('This goes once MusicBrainz has the information and this library has read it.', 'success', 3600);
    return item;
  } catch (error) {
    showToast(error.message, 'error', 3600);
    return null;
  }
}

// Each dialog below hears clicks on its own markup: the element around it outlives the dialog.

// --- One contribution's review -------------------------------------------------------------------------------------

function contributionSourcesHtml(field) {
  return field.sources.map((source) => (/^https:\/\//.test(source.url || '')
    ? `<a class="ui-text-link" href="${escapeHtml(source.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(source.name)}</a>`
    : `<span>${escapeHtml(source.name)}</span>`)).join(', ');
}

function contributionValueHtml(value) {
  return Array.isArray(value) ? `<ol class="contribution-review__list">${value.map((line) => `<li>${escapeHtml(line)}</li>`).join('')}</ol>`
    : `<span>${escapeHtml(value ?? '')}</span>`;
}

// One value under its switch: in a box as a form holds it (it is not typed here), a list as a list. A disc's tracks
// stand in its table instead (`shown` false).
function buildContributionFieldHtml(field, index, chosen, shown = true) {
  const value = !shown ? '' : Array.isArray(field.value) ? `<div class="contribution-review__value">${contributionValueHtml(field.value)}</div>`
    : `<div class="app-form-field"><input type="text" readonly value="${escapeHtml(field.value ?? '')}" aria-label="${escapeHtml(field.label)}"></div>`;
  const notes = [field.problem, field.weak && `${field.weak} Turn it on only if you know it is right.`,
    ...field.others.map((other) => `${other.source} says: ${other.value}`)].filter(Boolean);
  return `<div class="contribution-review__field" data-contribution-field="${index}">
    ${ButtonComponent.renderSwitch({ id: `contribution-field-${index}`, label: field.label, checked: chosen.has(field.key),
    disabled: Boolean(field.problem), attributes: { 'data-contribution-choice': index } })}
    ${value}
    ${field.current ? `<div class="utility-detail-meta contribution-review__note">On MusicBrainz now: ${contributionValueHtml(field.current)}</div>` : ''}
    <div class="utility-detail-meta contribution-review__note">From ${contributionSourcesHtml(field)}</div>
    ${notes.map((note) => `<div class="utility-detail-meta contribution-review__note">${escapeHtml(note)}</div>`).join('')}
  </div>`;
}

// What pressing the button does, in one line. A page MusicBrainz takes no values for is filled in there by hand.
function contributionOpensText(draft) {
  if (draft.mode === 'link') return 'Opens Discogs. Nothing is filled in.';
  const address = draft.mode === 'form' ? draft.form.url : draft.page;
  const [, what, , edits] = /^https:\/\/musicbrainz\.org\/([a-z-]+)\/([^/]+)(\/edit)?/.exec(address) || [];
  const thing = { artist: 'artist', recording: 'recording', series: 'series', 'release-group': 'album' }[what] || 'release';
  if (draft.mode !== 'form') return `Opens this ${thing} on MusicBrainz for editing. Copy these changes in there.`;
  if (edits) return `Opens this ${thing} on MusicBrainz for editing, with these changes filled in.`;
  return `Opens MusicBrainz's Add ${thing === 'artist' ? 'Artist' : 'Release'} page, filled in.`;
}

// A new release's disc: its titles, lengths and track artists are each a value of their own, shown in one table.
const CONTRIBUTION_DISC_PART = /^disc-(\d+)-(titles|lengths|artists)$/;
const contributionDiscOf = (field) => (Array.isArray(field.value) && CONTRIBUTION_DISC_PART.exec(field.key)?.[1]) || '';

function buildContributionTracksHtml(draft, disc) {
  const lines = (part) => draft.fields.find((field) => field.key === `disc-${disc}-${part}`)?.value || [];
  const [titles, lengths, artists] = ['titles', 'lengths', 'artists'].map(lines);
  // "A1. Ebb": the number as the release prints it, then the title.
  const apart = (line) => /^(.*?)\. (.*)$/s.exec(String(line)) || ['', '', String(line)];
  const rows = Array.from({ length: Math.max(titles.length, lengths.length) }, (_, place) => {
    const [, number, title] = apart(titles[place] ?? `${place + 1}. `);
    return { key: String(place), cells: { number: escapeHtml(number), title: escapeHtml(title),
      artist: escapeHtml(apart(artists[place] ?? '')[2]), length: escapeHtml(lengths[place] ?? '') } };
  });
  const artist = artists.length ? [{ key: 'artist', label: 'Artist' }] : [];
  return buildCompactDataTable({ id: `contribution-tracks-${disc}`, ariaLabel: `Disc ${disc}: tracks`, headers: 'visible', frame: 'outline', mobile: 'stack',
    columns: `auto minmax(0, 1.4fr)${artist.length ? ' minmax(0, 1fr)' : ''} auto`,
    columnsConfig: [{ key: 'number', label: '#' }, { key: 'title', label: 'Title' }, ...artist, { key: 'length', label: 'Length' }], rows });
}

// The single values in boxes side by side, then each list, then each disc's switches over its track table.
function buildContributionReviewHtml(draft, chosen) {
  const fields = draft.fields.map((field, index) => ({ field, index, disc: contributionDiscOf(field) }));
  const block = ({ field, index, disc }) => buildContributionFieldHtml(field, index, chosen, !disc);
  const boxes = fields.filter(({ field }) => !Array.isArray(field.value));
  return `<div class="contribution-review">
    <p class="utility-detail-meta">${escapeHtml(contributionOpensText(draft))}</p>
    ${boxes.length ? `<div class="contribution-review__boxes">${boxes.map(block).join('')}</div>` : ''}
    ${fields.filter(({ field, disc }) => Array.isArray(field.value) && !disc).map(block).join('')}
    ${[...new Set(fields.map(({ disc }) => disc).filter(Boolean))].map((disc) => `${
    fields.filter((entry) => entry.disc === disc).map(block).join('')}${buildContributionTracksHtml(draft, disc)}`).join('')}
  </div>`;
}

// What the last review left on, or what its evidence settles. A value with thin evidence starts off in every
// review: what was saved may have rested on more than it does now.
function contributionChoice(item) {
  const saved = item.chosen_fields && new Set(item.chosen_fields);
  return new Set(item.draft.fields.filter((field) => !field.problem && (saved ? saved.has(field.key) && !field.weak : field.on))
    .map((field) => field.key));
}

// A value that cannot go without another one (a disc's lengths without its tracks) is left out with it.
function contributionChosenFields(draft, chosen) {
  return draft.fields.filter((field) => chosen.has(field.key) && !field.problem && (!field.needs || chosen.has(field.needs)));
}

function contributionIsReady(draft, chosen) {
  const count = contributionChosenFields(draft, chosen).length;
  return draft.fields.every((field) => !field.required || (chosen.has(field.key) && !field.problem))
    && (draft.mode === 'link' || count > 0) && count <= (draft.form?.most ?? Infinity);
}

// The edit note names where the chosen values are from: public pages by address, the library's files in words that are
// true for whoever submits, also when the files are another user's.
function contributionEditNote(fields, longest = Infinity) {
  const own = { tags: 'The tags of a digital copy', measured: 'The track lengths of a digital copy', owner: 'Set by hand, without a source' };
  const lines = new Set(fields.flatMap((field) => field.sources.map((source) => source.url || own[source.kind] || '')).filter(Boolean));
  let length = 0;
  const kept = [...lines].filter((line) => { length += line.length; return length <= longest; });
  return kept.length ? ['Sources:', ...kept].join('\n') : '';
}

// The form as MusicBrainz documents it. Lists are numbered from 0 among the values left on.
function composeContributionForm(draft, chosen, back = null, typed = null) {
  const fields = contributionChosenFields(draft, chosen);
  const places = new Map();
  const place = (prefix, item) => {
    const items = places.get(prefix) || places.set(prefix, []).get(prefix);
    if (!items.includes(item)) items.push(item);
    return items.indexOf(item);
  };
  const inputs = fields.flatMap((field) => field.inputs.map(([name, value]) => {
    const [prefix, rest] = name.split('{}');
    return rest === undefined ? [name, value] : [`${prefix}${place(prefix, field.item)}${rest}`, value];
  }));
  // A GET's values are its address, which MusicBrainz's server takes only up to a length.
  const longest = draft.form.method === 'get' ? 1200 : Infinity;
  const note = typed === null ? contributionEditNote(fields, longest) : contributionTypedNote(typed).slice(0, longest);
  if (draft.form.note && note) inputs.push([draft.form.note, note]);
  if (draft.form.method === 'post' && back) inputs.push(['redirect_uri', back.address]);
  return { method: draft.form.method, url: draft.form.url, inputs };
}

// Runs inside the user's click, or the browser would block the tab. Only a new release's form carries a return address.
function openContributionPage(draft, chosen, back = null, typed = null) {
  if (draft.mode !== 'form') {
    if (/^https:\/\/(?:musicbrainz\.org|www\.discogs\.com)\//.test(draft.page)) window.open(draft.page, '_blank', 'noopener,noreferrer');
    return;
  }
  const { method, url, inputs } = composeContributionForm(draft, chosen, back, typed);
  if (!url.startsWith('https://musicbrainz.org/')) return;
  const form = document.createElement('form');
  Object.assign(form, { method, action: url, target: '_blank', rel: 'noopener noreferrer', acceptCharset: 'UTF-8', hidden: true });
  inputs.forEach(([name, value]) => {
    const input = document.createElement('textarea');
    Object.assign(input, { name, value });
    form.append(input);
  });
  document.body.append(form);
  form.submit();
  form.remove();
}

// What the page does not hold yet: every value of a page without a way in, and what a form takes no field for.
function contributionCopies(draft, chosen, typed = null) {
  const fields = contributionChosenFields(draft, chosen);
  const values = fields.filter((field) => draft.mode !== 'form' || !field.inputs.length)
    .map((field) => ({ label: field.label, value: field.value, current: field.current }));
  const note = draft.mode === 'form' && draft.form.note ? '' : typed === null ? contributionEditNote(fields) : contributionTypedNote(typed);
  return note ? [...values, { label: 'Edit note', value: note, current: null }] : values;
}

function buildContributionCopiesHtml(copies) {
  return `<div class="contribution-review">
    ${copies.map((copy, index) => `<div class="contribution-review__field contribution-review__field--copy">
      <strong>${escapeHtml(copy.label)}</strong>
      ${ButtonComponent.renderActionButton({ icon: 'copy', ariaLabel: `Copy ${copy.label}`, title: 'Copy', size: 'small', presentation: 'bare',
    attributes: { 'data-contribution-copy': index } })}
      <div class="contribution-review__value">${contributionValueHtml(copy.value)}</div>
      ${copy.current ? `<div class="utility-detail-meta contribution-review__note">On MusicBrainz now: ${contributionValueHtml(copy.current)}</div>` : ''}
    </div>`).join('')}
    <div>${ButtonComponent.renderButton({ label: 'Open the page again', size: 'small', attributes: { 'data-contribution-open': '1' } })}</div>
  </div>`;
}

async function copyContributionValue(value) {
  try {
    await navigator.clipboard.writeText(Array.isArray(value) ? value.join('\n') : String(value ?? ''));
    showToast('Copied.', 'success', 1600);
  } catch {
    showToast('The browser did not allow copying. Select the text instead.', 'error', 3200);
  }
}

// --- The review inside Settings ------------------------------------------------------------------------------------
// It takes the list's place in the window, with its actions in the window's footer.

const contributionTypedNote = (typed) => String(typed ?? '').replace(/\r\n?/g, '\n').trim();

// The note that goes with the edit: written from the sources of the values left on, and the user's to change.
function contributionNoteOf(review) {
  return review.note ?? contributionEditNote(contributionChosenFields(review.item.draft, review.chosen));
}

function buildContributionNoteHtml(review) {
  return `<label class="app-form-field"><span>Edit note</span><textarea rows="4" maxlength="4000" spellcheck="false" data-contribution-note="1">${
    escapeHtml(contributionNoteOf(review))}</textarea></label>`;
}

// Every public page a value rests on, once each.
function buildContributionProofHtml(draft) {
  const pages = [...new Set(draft.fields.flatMap((field) => field.sources.map((source) => source.url || ''))
    .filter((address) => /^https:\/\//.test(address)))];
  return pages.length ? `<div class="contribution-review__field"><strong>Proof</strong>${pages.map((address) => `<div class="contribution-review__note">
      <a class="ui-text-link" href="${escapeHtml(address)}" target="_blank" rel="noopener noreferrer">${escapeHtml(address)}</a></div>`).join('')}</div>` : '';
}

// What the note's box holds now; null where there is none on screen.
function readContributionNote() {
  const box = getUtilityModalElements().detail?.querySelector?.('[data-contribution-note]');
  return box ? box.value : null;
}

// The page header of the open review: the album, and under it its artist and year. Null where none is open.
function contributionReviewHeader() {
  const { review } = contributions;
  if (!review) return null;
  const { title, artist, year } = review.item || review.row;
  return { title: title || '', summary: [artist, year].filter(Boolean).join(' \u00b7 ') };
}

function buildContributionReviewViewHtml() {
  const { review } = contributions;
  const { row, item, chosen, copies, failed } = review;
  const shown = item || row;
  const action = contributionKind(shown)[2];
  const heading = !copies ? action : copies.length ? 'Copy these into MusicBrainz' : 'MusicBrainz is open in a new tab';
  const body = failed ? buildOnPageAlertHtml({ severity: 'error', message: failed })
    : !item ? '<div class="utility-empty-state">Loading…</div>'
      : copies ? `${buildContributionCopiesHtml(copies)}${shown.kind === CONTRIBUTION_RELATIONSHIP
        ? '<p class="utility-detail-meta">Its entry in Problematic Files goes once MusicBrainz has the relationship and this library has read it.</p>' : ''}`
        : !item.draft.fields.length && item.draft.mode !== 'link' ? `<div class="utility-empty-state">${escapeHtml(item.draft.notes.at(-1) || '')}</div>`
          : `${buildContributionReviewHtml(item.draft, chosen)}${
          item.draft.mode === 'link' ? '' : buildContributionNoteHtml(review)}${buildContributionProofHtml(item.draft)}`;
  // The app's page header with its back arrow. The X that closes all of it is the Settings window's own. A phone's page
  // has a header of its own, which shows the same (syncMobileUtilityContext).
  const back = ButtonComponent.renderActionButton({ icon: 'back', presentation: 'bare', ariaLabel: 'Back to MusicBrainz editor',
    title: 'Back to MusicBrainz editor', className: 'gallery-action-button page-gallery-bar__back', attributes: { 'data-contribution-back': '1' } });
  return `<div class="contributions" data-contribution-review-view="${escapeHtml(shown.id)}">
    <div class="contributions__bar"><section class="gallery-bar page-gallery-bar" data-gallery-bar data-gallery-bar-instance="contribution-review" aria-label="MusicBrainz edit">
      ${buildGalleryBarContentsHtml({ leadingHtml: back, ...contributionReviewHeader() })}
    </section></div>
    ${shown.kind ? `<div class="utility-album-problem-labels">${contributionLabelHtml(shown)}</div>` : ''}
    ${buildUtilitySectionHeading(heading)}
    ${body}
  </div>`;
}

// The window's footer holds the review's actions, the solid one last; it goes with the review.
function syncContributionFooter() {
  const { review } = contributions;
  if (typeof mountUtilityPageFooter !== 'function') return;
  if (!review || state.utility.activeTab !== 'contributions') {
    if (contributions.footer) unmountUtilityPageFooter();
    contributions.footer = false;
    return;
  }
  const { item, chosen, copies } = review;
  contributions.footer = Boolean(mountUtilityPageFooter('contributions', copies && item.kind === CONTRIBUTION_RELATIONSHIP ? {
    showReset: false, canSave: true, secondary: false, primary: { label: 'Done', action: leaveContributionReview },
  } : copies ? {
    showReset: false, canSave: true, secondary: { label: 'Not yet', action: leaveContributionReview },
    primary: { label: 'I submitted it', action: () => { void changeContributionState(item.id, 'submitted').then(leaveContributionReview); } },
  } : {
    showReset: false, canSave: Boolean(item) && contributionIsReady(item.draft, chosen),
    secondary: { label: 'Back', action: leaveContributionReview },
    primary: { label: contributionKind(item || review.row)[2], action: openContributionFromReview },
  }));
}

// Runs inside the click on the footer's button, as the browser asks for a new tab.
function openContributionFromReview() {
  const { review } = contributions;
  const { item, chosen, back } = review;
  // The note as it stands in its box, changed or not.
  review.note = readContributionNote();
  openContributionPage(item.draft, chosen, back, review.note);
  if (item.draft.mode === 'link') { leaveContributionReview(); return; }
  review.copies = contributionCopies(item.draft, chosen, review.note);
  renderOpenContributions();
  if (item.kind !== CONTRIBUTION_RELATIONSHIP) void changeContributionState(item.id, 'opened', [...chosen], back?.key);
}

// What the tab scrolls in: its own pane, or on a phone the page around Settings.
function contributionScroller() {
  const { overlay, detail } = getUtilityModalElements();
  return (overlay?.classList?.contains?.('is-mobile-page') && document.getElementById('mobile-page-outlet')) || detail;
}

// Every way back out of a review. On a phone it is a step in the page's history, which then closes the review.
function leaveContributionReview() {
  if (typeof leaveMobileUtilityDetail !== 'function' || !leaveMobileUtilityDetail()) closeContributionReview();
}

// The review a phone's history step names, by its row's id; '' is the list.
function showContributionReview(id) {
  if (!id) closeContributionReview();
  else if (String(contributions.review?.id) !== id) void openContributionReview(id.includes(':') ? id : Number(id));
}

// Back to the list as it was left: its rows, its filter and its place.
function closeContributionReview() {
  const { review } = contributions;
  if (!review) return;
  contributions.review = null;
  // The list is read once it is what the user goes back to.
  if (contributions.counts || contributions.about || contributions.loading) renderOpenContributions(); else void loadContributionPage();
  const scroller = contributionScroller();
  if (scroller) scroller.scrollTop = review.scroll;
}

// The review is on screen at once with what its row says; its values are read by key and take their place after.
async function openContributionReview(id, row = (contributions.about || contributions.items).find((shown) => shown.id === id)) {
  const inTab = state.utility.activeTab === 'contributions';
  const relationship = String(id).includes(':');
  const review = { id, row: row || { id, kind: relationship ? CONTRIBUTION_RELATIONSHIP : '', title: '', artist: '' }, item: null, chosen: new Set(), back: null, copies: null, failed: '',
    note: null, scroll: inTab ? contributionScroller()?.scrollTop || 0 : 0 };
  contributions.review = review;
  activeAppFormDialog?.close?.();
  if (!showContributionsTab()) { contributions.review = null; return; }
  if (typeof openMobileUtilityDetail === 'function') openMobileUtilityDetail(String(id));
  try {
    review.item = relationship ? await readContributions(`/api/contributions/relationships/${encodeURIComponent(id)}`)
      : await readContributions(`/api/contributions/${encodeURIComponent(id)}`);
    review.chosen = contributionChoice(review.item);
    review.back = contributionReturn(review.item);
  } catch (error) {
    review.failed = error.message;
  }
  if (contributions.review === review) renderOpenContributions();
}

// The tab itself, from its top, from Problematic Files too. False where the user may not open it.
function showContributionsTab() {
  if (state.utility.activeTab === 'contributions') renderOpenContributions();
  else if (setUtilityActiveTab('contributions') !== 'contributions') return false;
  else renderUtilityModalContent();
  const scroller = contributionScroller();
  if (scroller) scroller.scrollTop = 0;
  return true;
}

// The tab is on screen at the click; what the album or artist has is read by key and takes its place after.
async function openContributionsAbout(by, value) {
  if (by === 'relationship') {
    contributions.about = null;
    await openContributionReview(value);
    return;
  }
  const waiting = [];
  const asked = { by, value, loading: true, failed: '' };
  Object.assign(contributions, { about: waiting, asked, review: null });
  if (!showContributionsTab()) { contributions.about = null; return; }
  let items = waiting;
  try { ({ items } = await readContributions(`/api/contributions/about?${new URLSearchParams({ [by]: value })}`)); } catch (error) {
    asked.failed = error.message;
  }
  // The user went on to the whole list or to another album since.
  if (contributions.about !== waiting) return;
  asked.loading = false;
  if (items.length === 1 && items[0].view === 'open' && state.utility.activeTab === 'contributions') {
    contributions.about = null;
    await openContributionReview(items[0].id, items[0]);
    return;
  }
  contributions.about = items;
  renderOpenContributions();
}

// --- Clicks --------------------------------------------------------------------------------------------------------

function handleContributionEvent(event, items = contributions.about || contributions.items) {
  const target = event.target;
  const shown = contributions.review;
  if (target?.closest?.('[data-contribution-back]')) { leaveContributionReview(); return true; }
  if (target?.closest?.('[data-contributions-all]')) {
    contributions.about = null;
    if (contributions.counts) renderOpenContributions(); else void loadContributionPage();
    return true;
  }
  if (shown?.item && target?.closest?.('[data-contribution-review-view]')) {
    const choice = target.closest('[data-contribution-choice]');
    const copy = target.closest('[data-contribution-copy]');
    if (choice && !shown.copies) {
      const { key } = shown.item.draft.fields[Number(choice.dataset.contributionChoice)];
      // The note follows the values left on for as long as it is the one written here.
      const box = target.closest('[data-contribution-review-view]').querySelector?.('[data-contribution-note]');
      const written = box && contributionTypedNote(box.value) === contributionNoteOf({ ...shown, note: null });
      if (!shown.chosen.delete(key)) shown.chosen.add(key);
      choice.setAttribute('aria-checked', String(shown.chosen.has(key)));
      if (written) box.value = contributionNoteOf({ ...shown, note: null });
      syncContributionFooter();
      return true;
    }
    if (copy && shown.copies) { void copyContributionValue(shown.copies[Number(copy.dataset.contributionCopy)].value); return true; }
    if (shown.copies && target.closest('[data-contribution-open]')) { openContributionPage(shown.item.draft, shown.chosen, shown.back, shown.note); return true; }
  }
  const about = target?.closest?.('[data-contribute]');
  if (about) {
    event.preventDefault();
    void openContributionsAbout(about.dataset.contribute, about.dataset.contributeValue);
    return true;
  }
  if (target?.closest?.('[data-contributions-retry]')) {
    if (contributions.about) void openContributionsAbout(contributions.asked.by, contributions.asked.value); else void loadContributionPage();
    return true;
  }
  const review = target?.closest?.('[data-contribution-review]');
  if (review) {
    const id = Number(review.dataset.contributionReview);
    void openContributionReview(id);
    return true;
  }
  const release = target?.closest?.('[data-contribution-release]');
  if (release) {
    const made = items.find((item) => String(item.id) === release.getAttribute('data-contribution-release'))?.returned_mbid;
    if (/^[0-9a-f-]{36}$/.test(made || '')) window.open(`https://musicbrainz.org/release/${made}`, '_blank', 'noopener,noreferrer');
    return true;
  }
  for (const [name, next] of [['submitted', 'submitted'], ['reset', 'new']]) {
    const button = target?.closest?.(`[data-contribution-${name}]`);
    if (button) {
      ButtonComponent.setBusy(button, true);
      void changeContributionState(Number(button.getAttribute(`data-contribution-${name}`)), next).then((saved) => {
        // Beside one album or artist the row stays, without its actions.
        if (saved && items !== contributions.items) button.closest('.edits-queue-row-actions').textContent = CONTRIBUTION_VIEWS.find(([key]) => key === saved.view)?.[1] || '';
        else if (button.isConnected) ButtonComponent.setBusy(button, false);
      });
      return true;
    }
  }
  return false;
}
