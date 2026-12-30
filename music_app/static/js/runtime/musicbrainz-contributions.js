// Add to MusicBrainz and Fix in MusicBrainz (Delivery 8): the Contribute list, the review of one edit with its
// evidence, and MusicBrainz's own page, opened in a new tab. The user submits there; nothing here submits.
const CONTRIBUTION_ACTION = 'library.musicbrainz_contributions.manage';
// [name, what is asked for, the button that does it].
const CONTRIBUTION_KINDS = Object.freeze({
  add_release: ['Missing album', 'MusicBrainz has no info on this album.', 'Add to MusicBrainz'],
  add_edition: ['Missing edition', 'MusicBrainz has this album, but not this edition of it.', 'Add to MusicBrainz'],
  add_artist: ['Missing artist', 'MusicBrainz has no info on this artist.', 'Add to MusicBrainz'],
  tracklist: ['Tracks', 'Tracks are missing on MusicBrainz, or have other titles.', 'Fix in MusicBrainz'],
  track_lengths: ['Track lengths', 'Lengths are missing on MusicBrainz, or differ from your files.', 'Fix in MusicBrainz'],
  credits: ['Credits', 'The artist credit on MusicBrainz differs.', 'Fix in MusicBrainz'],
  release_details: ['Barcode, date, links', 'MusicBrainz lacks details of this release.', 'Fix in MusicBrainz'],
  release_type: ['Release type', 'MusicBrainz does not say what type of release this is.', 'Fix in MusicBrainz'],
  release_facts: ['Album facts', 'Web pages give facts MusicBrainz lacks.', 'Fix in MusicBrainz'],
  artist_link: ['Discogs link', 'MusicBrainz does not link this artist to Discogs.', 'Fix in MusicBrainz'],
  aliases: ['Aliases', 'MusicBrainz lacks names this artist is known by.', 'Fix in MusicBrainz'],
  memberships: ['Members', 'MusicBrainz may lack members of this group.', 'Fix in MusicBrainz'],
  artist_facts: ['Artist facts', 'Web pages give facts MusicBrainz lacks.', 'Fix in MusicBrainz'],
  recording_work: ['Songs without a work', 'This recording is not linked to its song.', 'Fix in MusicBrainz'],
  duplicate_recordings: ['Possible duplicates', 'One recording may be entered twice.', 'Fix in MusicBrainz'],
  discogs_missing: ['Discogs: missing', 'Discogs has no release that matches this album.', 'Open Discogs'],
  discogs_facts: ['Discogs: facts', 'Discogs lacks facts about this release.', 'Open Discogs'],
});
const CONTRIBUTION_VIEWS = Object.freeze([['open', 'To do'], ['submitted', 'Submitted'], ['applied', 'Applied'], ['dismissed', 'Dismissed']]);
const CONTRIBUTION_EMPTY = { open: 'Nothing to add or fix.', submitted: 'Nothing waits for MusicBrainz.',
  applied: 'Nothing you submitted has reached MusicBrainz yet.', dismissed: 'Nothing is dismissed.' };
const CONTRIBUTION_STATES = { prepared: 'Prepared', opened: 'Opened' };
const contributions = { view: 'open', kind: '', items: [], next: null, counts: null, mostCounted: 1000, loading: false, failed: '', load: 0, filling: null };

function canContribute() {
  return Boolean(window.AlbumHavenCapabilities?.allows?.(CONTRIBUTION_ACTION));
}

const contributionKind = (item) => CONTRIBUTION_KINDS[item.kind] || [item.kind, '', 'Open'];

// One album, track or artist's own contributions open from wherever it is shown. `by` is the route's name for it.
function buildContributionButtonHtml(by, value, label = 'Add to or fix in MusicBrainz') {
  if (!value || !canContribute()) return '';
  return ButtonComponent.renderButton({ label, size: 'small', attributes: { 'data-contribute': by, 'data-contribute-value': value } });
}

async function readContributions(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { Accept: 'application/json', ...(options.headers || {}) } });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer?.detail || 'Contributions are unavailable. Try again shortly.');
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

// --- The list (Settings, Contribute) -------------------------------------------------------------------------------

function contributionCountText(count) {
  return count > contributions.mostCounted ? `${contributions.mostCounted}+` : String(count);
}

function buildContributionKindsHtml() {
  const kinds = Object.entries(contributions.counts || {}).filter(([kind]) => CONTRIBUTION_KINDS[kind]);
  const row = (key, label, count) => window.NavigationTree.renderItem({ key, label, count, variant: 'panel', action: true,
    selected: key === (contributions.kind || 'all'), attributes: { 'data-contribution-kind': key } });
  return row('all', 'Everything', null)
    + kinds.map(([kind, count]) => row(kind, CONTRIBUTION_KINDS[kind][0], contributionCountText(count))).join('');
}

function buildContributionRowActionsHtml(item) {
  const button = (label, action, variant = 'secondary') => ButtonComponent.renderButton({ label, variant, size: 'small',
    attributes: { [`data-contribution-${action}`]: item.id } });
  if (item.view === 'applied') return '';
  if (item.view === 'dismissed') return button('Take back', 'reset');
  if (item.view === 'submitted') return `${item.returned_mbid ? button('Open release', 'release') : ''}${button('Not submitted', 'reset')}`;
  return `${button(contributionKind(item)[2], 'review', 'primary')}${
    item.state === 'opened' ? button('I submitted it', 'submitted') : ''}${button('Dismiss', 'dismiss')}`;
}

// The album's lookup reads this library's MusicBrainz service, which may be a copy an hour behind.
const CONTRIBUTION_MADE_NOTE = 'The album is matched to it here once this library\u2019s MusicBrainz source has the new release, which can take over an hour.';

function contributionTableRow(item) {
  const state = item.view === 'submitted' ? (item.returned_mbid ? 'Created on MusicBrainz' : 'Waiting for MusicBrainz')
    : CONTRIBUTION_STATES[item.view === 'open' ? item.state : ''];
  return { key: String(item.id), cells: {
    title: `${escapeHtml(item.title || '')}${state ? ` ${buildStatusBadgeHtml({ label: state, size: 'compact' })}` : ''}`,
    artist: escapeHtml(item.artist || ''),
    kind: `<span title="${escapeHtml(contributionKind(item)[1])}">${escapeHtml(contributionKind(item)[0])}</span>${
      item.view === 'submitted' && item.returned_mbid ? ` ${CONTRIBUTION_MADE_NOTE}` : ''}`,
    actions: `<span class="edits-queue-row-actions">${buildContributionRowActionsHtml(item)}</span>`,
  } };
}

function buildContributionTableHtml(id, items) {
  return buildCompactDataTable({ id, ariaLabel: 'What your library could contribute', headers: 'visible', frame: 'outline', mobile: 'stack',
    columns: 'minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, .8fr) minmax(250px, auto)',
    columnsConfig: [{ key: 'title', label: 'Title' }, { key: 'artist', label: 'Artist' }, { key: 'kind', label: 'What' },
      { key: 'actions', label: 'Actions', header: 'screen-reader', action: true }],
    rows: items.map(contributionTableRow) });
}

function buildContributionListHtml() {
  const { items, view, loading, failed, next, filling } = contributions;
  const body = items.length ? buildContributionTableHtml('contributions', items)
    : failed ? '' : `<div class="utility-empty-state">${loading || !contributions.counts ? 'Loading…' : CONTRIBUTION_EMPTY[view]}</div>`;
  return `<div class="contributions">
    ${buildUtilitySectionHeading('Contribute to MusicBrainz')}
    <p class="utility-detail-meta">Album Haven prepares an edit and opens MusicBrainz. You check it and submit it there, with your own account.</p>
    ${buildInPageTabsHtml({ id: 'contribution-views', label: 'Contributions', selectedKey: view,
    tabs: CONTRIBUTION_VIEWS.map(([key, label]) => ({ key, label })) })}
    ${filling ? buildOnPageAlertHtml({ severity: 'info',
    message: `Still listing what your library can contribute: ${Number(filling.done).toLocaleString('en-US')} of ${Number(filling.total).toLocaleString('en-US')} checked. The list grows until it is done.` }) : ''}
    <div id="contribution-list" role="tabpanel" aria-labelledby="contribution-views-${view}">
      ${failed ? buildOnPageAlertHtml({ severity: 'error', message: failed,
    actionsHtml: ButtonComponent.renderButton({ label: 'Try again', size: 'small', attributes: { 'data-contributions-retry': '1' } }) }) : ''}
      ${body}
      ${next && !failed ? `<div class="contributions__more">${ButtonComponent.renderButton({ label: 'Show more', disabled: loading,
    attributes: { 'data-contributions-more': '1' } })}</div>` : ''}
    </div>
  </div>`;
}

function renderUtilityContributions() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.list || !els.detail) return;
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Contribute';
  els.list.innerHTML = buildContributionKindsHtml();
  const focused = els.detail.contains?.(document.activeElement) ? document.activeElement.id : '';
  els.detail.innerHTML = buildContributionListHtml();
  mountInPageTabs(els.detail.querySelector?.('#contribution-views'), { onSelect: (view) => { void chooseContributionList({ view }); } });
  if (focused) document.getElementById(focused)?.focus?.({ preventScroll: true });
}

function renderOpenContributions() {
  if (state.utility.activeTab === 'contributions') renderUtilityContributions();
}

// The first page of the shown view and kind, or with `more` the page after the last row shown.
async function loadContributionPage({ more = false } = {}) {
  if (more && (contributions.loading || !contributions.next)) return;
  const load = ++contributions.load;
  const query = new URLSearchParams({ view: contributions.view });
  if (contributions.kind) query.set('kind', contributions.kind);
  if (more) {
    query.set('after_title', contributions.next.title);
    query.set('after_id', contributions.next.id);
  }
  contributions.loading = true;
  contributions.failed = '';
  renderOpenContributions();
  try {
    const page = await readContributions(`/api/contributions?${query}`);
    // Another view or kind was chosen since.
    if (load !== contributions.load) return;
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
  renderOpenContributions();
}

function loadUtilityContributions() {
  return loadContributionPage();
}

function chooseContributionList(change) {
  if (Object.entries(change).every(([key, value]) => contributions[key] === value)) return null;
  Object.assign(contributions, change, { items: [], next: null }, change.view ? { kind: '', counts: null } : {});
  return loadContributionPage();
}

// A row whose view no longer is the one shown leaves it; its kind's count follows.
function applyContributionState(item) {
  const index = contributions.items.findIndex((row) => row.id === item.id);
  if (index < 0) return;
  if (item.view === contributions.view) contributions.items[index] = item;
  else {
    contributions.items.splice(index, 1);
    const count = contributions.counts?.[item.kind];
    if (count && count <= contributions.mostCounted) contributions.counts[item.kind] = count - 1;
  }
  renderOpenContributions();
}

async function changeContributionState(id, next, fields, returnKey) {
  try {
    const item = await saveContributionState(id, next, fields, returnKey);
    applyContributionState(item);
    if (next === 'submitted') showToast('MusicBrainz will be asked again. This goes once it has the information.', 'success', 3600);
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

function buildContributionFieldHtml(field, index, chosen) {
  const notes = [field.problem, field.weak && `${field.weak} Turn it on only if you know it is right.`,
    ...field.others.map((other) => `${other.source} says: ${other.value}`)].filter(Boolean);
  return `<div class="contribution-review__field" data-contribution-field="${index}">
    ${ButtonComponent.renderSwitch({ id: `contribution-field-${index}`, label: field.label, checked: chosen.has(field.key),
    disabled: Boolean(field.problem), attributes: { 'data-contribution-choice': index } })}
    <div class="contribution-review__value">${contributionValueHtml(field.value)}</div>
    ${field.current ? `<div class="contribution-review__note">On MusicBrainz now: ${contributionValueHtml(field.current)}</div>` : ''}
    <div class="contribution-review__note">From ${contributionSourcesHtml(field)}</div>
    ${notes.map((note) => `<div class="contribution-review__note">${escapeHtml(note)}</div>`).join('')}
  </div>`;
}

function buildContributionReviewHtml(item, chosen, back = null) {
  const { draft } = item;
  return `<div class="contribution-review">
    <p class="utility-detail-meta">${escapeHtml(contributionKind(item)[1])}</p>
    ${draft.notes.map((note) => `<p class="utility-detail-meta">${escapeHtml(note)}</p>`).join('')}
    ${back ? `<p class="utility-detail-meta">MusicBrainz is also given this app's address (${escapeHtml(window.location.origin)}), so that it can send the new release's ID back here once you submit.</p>` : ''}
    ${draft.fields.map((field, index) => buildContributionFieldHtml(field, index, chosen)).join('')}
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
  return draft.fields.every((field) => !field.required || (chosen.has(field.key) && !field.problem))
    && (!draft.fields.length || contributionChosenFields(draft, chosen).length > 0);
}

// The edit note names where the chosen values are from: public pages by address, one's own files in words.
function contributionEditNote(fields) {
  const own = { tags: 'The tags of my own copy', measured: 'The lengths of my own copy’s tracks', owner: 'My own knowledge' };
  const lines = fields.flatMap((field) => field.sources.map((source) => source.url || own[source.kind] || '')).filter(Boolean);
  return lines.length ? ['Sources:', ...new Set(lines)].join('\n') : '';
}

// The form as MusicBrainz documents it. Lists are numbered from 0 among the values left on.
function composeContributionForm(draft, chosen, back = null) {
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
  const note = contributionEditNote(fields);
  if (draft.form.method === 'post' && note) inputs.push(['edit_note', note]);
  if (draft.form.method === 'post' && back) inputs.push(['redirect_uri', back.address]);
  return { ...draft.form, inputs };
}

// Runs inside the user's click, or the browser would block the tab. Only a new release's form carries a return address.
function openContributionPage(draft, chosen, back = null) {
  if (draft.mode !== 'form') {
    if (/^https:\/\/(?:musicbrainz\.org|www\.discogs\.com)\//.test(draft.page)) window.open(draft.page, '_blank', 'noopener,noreferrer');
    return;
  }
  const { method, url, inputs } = composeContributionForm(draft, chosen, back);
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
function contributionCopies(draft, chosen) {
  const fields = contributionChosenFields(draft, chosen);
  const values = fields.filter((field) => draft.mode !== 'form' || !field.inputs.length)
    .map((field) => ({ label: field.label, value: field.value, current: field.current }));
  const note = draft.mode === 'form' && draft.form.method === 'post' ? '' : contributionEditNote(fields);
  return note ? [...values, { label: 'Edit note', value: note, current: null }] : values;
}

function buildContributionCopiesHtml(item, copies) {
  return `<div class="contribution-review">
    ${item.draft.notes.map((note) => `<p class="utility-detail-meta">${escapeHtml(note)}</p>`).join('')}
    ${copies.map((copy, index) => `<div class="contribution-review__field contribution-review__field--copy">
      <span class="contribution-review__label">${escapeHtml(copy.label)}</span>
      ${ButtonComponent.renderActionButton({ icon: 'copy', ariaLabel: `Copy ${copy.label}`, title: 'Copy', size: 'small', presentation: 'bare',
    attributes: { 'data-contribution-copy': index } })}
      <div class="contribution-review__value">${contributionValueHtml(copy.value)}</div>
      ${copy.current ? `<div class="contribution-review__note">On MusicBrainz now: ${contributionValueHtml(copy.current)}</div>` : ''}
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

// Beside MusicBrainz's page: what is still to be typed there, and the user's word once it is submitted.
async function followContribution(item, chosen, back = null) {
  const copies = contributionCopies(item.draft, chosen);
  const submitted = await showAppFormDialog({
    title: copies.length ? 'Copy these into MusicBrainz' : 'MusicBrainz is open in a new tab', description: contributionSubtitle(item),
    wide: true, submitLabel: 'I submitted it', cancelLabel: 'Not yet', contentHtml: buildContributionCopiesHtml(item, copies),
    onMount: (content) => content.firstElementChild.addEventListener('click', (event) => {
      const copy = event.target.closest?.('[data-contribution-copy]');
      if (copy) void copyContributionValue(copies[Number(copy.dataset.contributionCopy)].value);
      else if (event.target.closest?.('[data-contribution-open]')) openContributionPage(item.draft, chosen, back);
    }),
  });
  if (submitted) await changeContributionState(item.id, 'submitted');
}

const contributionSubtitle = (item) => [contributionKind(item)[0], item.title, item.artist].filter(Boolean).join(' • ');

async function reviewContribution(id) {
  let item;
  try { item = await readContributions(`/api/contributions/${encodeURIComponent(id)}`); } catch (error) {
    showToast(error.message, 'error', 3600);
    return;
  }
  const chosen = contributionChoice(item);
  // Discogs is only linked to: nothing is prepared for it.
  const linkOnly = item.draft.mode === 'link';
  const back = contributionReturn(item);
  activeAppFormDialog?.close?.();
  const answer = await showAppFormDialog({
    title: contributionKind(item)[2], description: contributionSubtitle(item), wide: true,
    contentHtml: buildContributionReviewHtml(item, chosen, back), submitLabel: linkOnly ? 'Open Discogs' : 'Open in MusicBrainz',
    alternateLabel: linkOnly ? '' : 'Save for later',
    submitEnabled: contributionIsReady(item.draft, chosen),
    onMount: (content, dialog) => content.firstElementChild.addEventListener('click', (event) => {
      const choice = event.target.closest?.('[data-contribution-choice]');
      if (!choice) return;
      const { key } = item.draft.fields[Number(choice.dataset.contributionChoice)];
      if (!chosen.delete(key)) chosen.add(key);
      choice.setAttribute('aria-checked', String(chosen.has(key)));
      dialog.setSubmitEnabled(contributionIsReady(item.draft, chosen));
    }),
    onSubmit: () => { openContributionPage(item.draft, chosen, back); return 'opened'; },
    onAlternate: () => 'prepared',
  });
  if (!answer || linkOnly) return;
  await changeContributionState(id, answer, [...chosen], answer === 'opened' ? back?.key : undefined);
  if (answer === 'opened') await followContribution(item, chosen, back);
}

async function openContributionsAbout(by, value) {
  let items;
  try { ({ items } = await readContributions(`/api/contributions/about?${new URLSearchParams({ [by]: value })}`)); } catch (error) {
    showToast(error.message, 'error', 3600);
    return;
  }
  if (!items.length) { showToast('Nothing to add or fix on MusicBrainz here.', 'info', 2800); return; }
  if (items.length === 1 && items[0].view === 'open') { await reviewContribution(items[0].id); return; }
  activeAppFormDialog?.close?.();
  void showAppFormDialog({ title: 'Add to or fix in MusicBrainz', mode: 'reading', contentHtml: `<div>${buildContributionTableHtml('contributions-about', items)}</div>`,
    onMount: (content) => content.firstElementChild.addEventListener('click', (event) => {
      if (handleContributionEvent(event, items)) event.stopPropagation();
    }) });
}

// --- Clicks --------------------------------------------------------------------------------------------------------

function handleContributionEvent(event, items = contributions.items) {
  const target = event.target;
  const about = target?.closest?.('[data-contribute]');
  if (about) {
    event.preventDefault();
    void openContributionsAbout(about.dataset.contribute, about.dataset.contributeValue);
    return true;
  }
  const kind = target?.closest?.('[data-contribution-kind]');
  if (kind) {
    event.preventDefault();
    const key = kind.dataset.contributionKind;
    void chooseContributionList({ kind: key === 'all' ? '' : key });
    return true;
  }
  if (target?.closest?.('[data-contributions-more]')) { void loadContributionPage({ more: true }); return true; }
  if (target?.closest?.('[data-contributions-retry]')) { void loadContributionPage(); return true; }
  const review = target?.closest?.('[data-contribution-review]');
  if (review) {
    void reviewContribution(Number(review.dataset.contributionReview));
    return true;
  }
  const release = target?.closest?.('[data-contribution-release]');
  if (release) {
    const made = items.find((item) => String(item.id) === release.getAttribute('data-contribution-release'))?.returned_mbid;
    if (/^[0-9a-f-]{36}$/.test(made || '')) window.open(`https://musicbrainz.org/release/${made}`, '_blank', 'noopener,noreferrer');
    return true;
  }
  for (const [name, next] of [['submitted', 'submitted'], ['dismiss', 'dismissed'], ['reset', 'new']]) {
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
