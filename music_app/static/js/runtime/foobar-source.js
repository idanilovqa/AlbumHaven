// The foobar2000 page of Settings: its two files, how far a read is, what was found, sync and the setup guide.

const FOOBAR_SOURCE_PATHS = {
  read: '/utilities/integrations/foobar/source',
  import: '/utilities/integrations/foobar/source/import',
  sync: '/utilities/integrations/foobar/source/sync',
  remove: '/utilities/integrations/foobar/source/remove',
};
const FOOBAR_FILES = {
  database: { title: 'Database', hint: 'metadb.sqlite holds plays, exact play times and stars. customdb_sqlite.db adds loved songs and older plays: choose both.',
    browse: 'Choose the database file', accept: '.sqlite,.db', multiple: true },
  statistics: { title: 'Playback statistics', hint: 'Optional: an XML export, a Text Tools text file, or a foobar2000 1.x index-data file.',
    browse: 'Choose a playback statistics file', accept: '', multiple: false },
};
const FOOBAR_STEPS = {
  database: 'Reading the database', statistics: 'Reading playback statistics', matching: 'Finding the songs in your library',
  comparing: 'Comparing plays with Last.fm and Album Haven', applying: 'Applying ratings and loved songs',
};
// A removal is followed step by step like a read.
const FOOBAR_REMOVAL_STEPS = {
  removing_taste: 'Removing ratings and loved songs foobar2000 set', removing_lastfm: 'Counting Last.fm plays again',
  removing_plays: 'Removing foobar2000 plays',
};
const FOOBAR_REMOVE_HISTORY_MESSAGE = 'This removes every play imported from foobar2000 from your library: your play counts go down by them. '
  + 'Ratings and loved songs the import set are removed too, except where you changed them since. The connection to the foobar2000 files is removed with them. '
  + 'Your Last.fm and Album Haven plays stay, and foobar2000 itself and its files are not touched.';
const FOOBAR_PATH_PLACEHOLDER ='Choose the file, or type its path or network share (\\\\server\\share\\…)';
const FOOBAR_UPLOAD_PART_BYTES = 8 * 1024 * 1024;
const FOOBAR_SAMPLE_BYTES = 1024;

function foobarSourceOwner() {
  return state.utility.foobarSource = state.utility.foobarSource || {};
}

const foobarCount = value => Number(value || 0).toLocaleString('en-US');

function isFoobarReading(owner) {
  const status = owner.status || {};
  return Boolean(owner.sending) || status.phase === 'reading' || (status.reading && status.phase !== 'not_chosen')
    || (status.phase === 'preview' && status.imported);
}

// The files stay on the page from the choice on. A path can be typed or pasted whenever the source may be managed,
// from any computer: it is a path as the computer Album Haven runs on sees it, a network share included. A file
// chosen in place of an imported one is read too; what was imported stays.
function buildFoobarFilesPart(owner) {
  const status = owner.status;
  const draft = owner.draft || {};
  const acting = Boolean(owner.busy) || status.phase === 'removing';
  const locked = status.can_manage !== true || status.phase === 'removing' || Boolean(owner.sending);
  const connected = Boolean(status.database || status.statistics);
  // Cancel and Discard end a source that is not imported; once it is, this only forgets where its files are.
  const disconnect = status.imported && connected ? window.ButtonComponent.renderActionButton({
    icon: 'delete', semantic: 'destructive', ariaLabel: 'Remove foobar connection', title: 'Removes foobar connection',
    disabled: acting || status.can_manage !== true, attributes: { 'data-foobar-source-disconnect': '1' } }) : '';
  // Shown with the history it removes, under the statistics file.
  const removeHistory = status.imported ? `<div class="settings-integration-actions foobar-file__actions">${window.ButtonComponent.renderButton({
    label: 'Remove foobar2000 history', icon: 'delete', variant: 'destructive', disabled: acting || status.can_manage !== true,
    attributes: { 'data-foobar-source-remove': '1' } })}</div>` : '';
  const rows = Object.entries(FOOBAR_FILES).map(([role, file]) => {
    const held = status[role];
    const chosen = draft[role];
    const uploaded = chosen ? Boolean(chosen.files) : held?.uploaded;
    const value = chosen ? (chosen.location ?? chosen.files.map(item => item.name).join(', ')) : (held?.location || held?.name || '');
    const note = uploaded
      ? 'This file is not on the computer Album Haven runs on, so it is sent there and read once. To keep following it, type its full path on that computer.'
      : file.hint;
    return `<div class="foobar-file" data-foobar-file="${role}">
      <label class="foobar-file__title" for="foobar-file-${role}">${file.title}</label>
      ${window.AlbumHavenPathInput.render({
        value, ariaLabel: file.title, placeholder: FOOBAR_PATH_PLACEHOLDER, disabled: locked, canBrowse: true, browseLabel: file.browse,
        inputAttributes: { id: `foobar-file-${role}`, 'data-foobar-source-field': role }, browseAttributes: { 'data-foobar-source-browse': role },
        trailingHtml: role === 'database' ? disconnect : '',
      })}
      <input type="file" hidden data-foobar-source-file="${role}"${file.accept ? ` accept="${file.accept}"` : ''}${file.multiple ? ' multiple' : ''}>
      <p class="foobar-note">${escapeHtml(note)}</p>${role === 'statistics' ? removeHistory : ''}</div>`;
  }).join('');
  const zone = draft.zone ?? status.zone ?? (Intl.DateTimeFormat().resolvedOptions().timeZone || '');
  return `<section class="library-settings-section">${buildUtilitySectionHeading('Foobar2000')}
    ${rows}
    <div class="foobar-file"><label class="foobar-file__title" for="foobar-zone">Time zone</label>
      <input id="foobar-zone" class="utility-search-input foobar-zone" type="text" value="${escapeHtml(zone)}" data-foobar-source-field="zone" autocomplete="off" placeholder="Europe/Riga" ${locked || status.imported ? 'disabled' : ''}>
      <p class="foobar-note">Of the computer foobar2000 runs on.</p></div>
    ${owner.error ? `<p class="foobar-error" role="alert" data-foobar-source-error>${escapeHtml(owner.error)}</p>` : ''}</section>`;
}

function buildFoobarProgress(owner) {
  const status = owner.status;
  const progress = status.progress || {};
  const roles = ['statistics', 'database'].filter(role => status[role]);
  const steps = owner.sending ? [['sending', `Sending ${owner.sending.name}`]]
    : status.phase === 'removing' ? Object.entries(FOOBAR_REMOVAL_STEPS)
      : [...roles, 'matching', 'comparing', ...(status.imported ? ['applying'] : [])].map(key => [key, FOOBAR_STEPS[key]]);
  const now = owner.sending ? 0 : steps.findIndex(([key]) => key === progress.step);
  const done = Number(owner.sending ? owner.sending.done : progress.processed) || 0;
  const total = Number(owner.sending ? owner.sending.total : progress.total) || 0;
  const megabytes = bytes => `${foobarCount(Math.round(bytes / 1048576))} MB`;
  const amount = owner.sending ? `${megabytes(done)} of ${megabytes(total)}`
    : status.phase === 'removing' ? (total ? `${foobarCount(done)} of ${foobarCount(total)} records` : '')
    : progress.saving ? `Saving ${foobarCount(progress.saving)} songs`
      : done ? `${foobarCount(done)} of ${foobarCount(total)} records` : total ? `${foobarCount(total)} songs` : '';
  const share = done && total ? Math.min(100, Math.round(done / total * 100)) : null;
  return `<ol class="foobar-steps" data-foobar-source-progress>${steps.map(([, label], index) => {
    const at = index < now ? 'done' : index === now ? 'now' : 'next';
    return `<li class="foobar-step" data-step-state="${at}"${at === 'now' ? ' aria-current="step"' : ''}><span class="foobar-step__mark" aria-hidden="true"></span>
      <span>${escapeHtml(label)}</span>${at === 'now' && amount ? `<span class="foobar-step__amount">${escapeHtml(amount)}</span>` : ''}
      ${at === 'now' ? `<span class="foobar-bar" role="progressbar" aria-label="${escapeHtml(label)}"${share === null ? '' : ` aria-valuemin="0" aria-valuemax="100" aria-valuenow="${share}"`}><span${share === null ? ' data-unknown' : ` style="width:${share}%"`}></span></span>` : ''}</li>`;
  }).join('')}</ol>${now < 0 ? `<p class="foobar-note">${status.phase === 'removing' && progress.step ? 'Stopping the read that was running…' : 'Waiting for its turn…'}</p>` : ''}`;
}

// Each group adds up: the plays below their total, and the songs found and not found.
function buildFoobarNumbers(status) {
  const preview = status.preview || {};
  const row = (label, value, options = {}) => `<div class="foobar-number${options.total ? ' is-total' : ''}"><dt>${label}${options.note ? `<small>${options.note}</small>` : ''}</dt><dd>${options.action || ''}<span>${foobarCount(value)}</span></dd></div>`;
  const missing = Number(preview.songs) - Number(preview.matched);
  const show = missing > 0 ? `<span class="foobar-number__more">${window.ButtonComponent.renderButton({ label: 'See which', className: 'ui-text-link', attributes: { 'data-foobar-missing': '1' } })}</span>` : '';
  const shared = Number(preview.shared) || 0;
  const other = status.has_lastfm ? 'Last.fm or Album Haven has them too, so they are not added again'
    : 'Album Haven has them too. Your Last.fm history is not imported yet; when it is, plays both have are counted once';
  const corrected = Number(preview.corrected)
    ? `<p class="foobar-note">foobar2000 stored ${foobarCount(preview.corrected)} winter play times one hour early. Album Haven corrected them, using the first and last play foobar2000 keeps separately and exactly for each song.</p>` : '';
  return `<div class="foobar-numbers" data-foobar-source-preview>
    <h5>Plays</h5><dl>
      ${row('With a date and time', Number(preview.foobar_plays) - Number(preview.undated))}
      ${row('Only counted', preview.undated, { note: 'foobar2000 knows how often, not when' })}
      ${row('Already in your play counts', shared ? -shared : 0, { note: other })}
      ${row(status.imported ? 'Added to your play counts' : 'New plays to add', preview.only_foobar, { total: true })}</dl>
    <h5>Songs with plays or stars in foobar2000</h5><dl>
      ${row('In your library', preview.matched)}
      ${row('Not found in your library', missing, { action: show })}
      ${row('All', preview.songs, { total: true })}</dl>
    <h5>Ratings</h5><dl>${row('Songs with stars', preview.rated)}</dl>${corrected}</div>`;
}

function buildFoobarStatePart(owner) {
  const status = owner.status;
  const locked = Boolean(owner.busy) || status.can_manage !== true;
  const button = options => window.ButtonComponent.renderButton(options);
  // Ends a source that is not imported yet. An imported one has its own two controls beside its files.
  const remove = (label, icon = 'close') => button({ label, icon, disabled: locked, attributes: { 'data-foobar-source-remove': '1' } });
  const wrap = (title, body) => `<section class="library-settings-section" data-foobar-source-state>${buildUtilitySectionHeading(title)}${body}</section>`;
  const actions = html => `<div class="settings-integration-actions">${html}</div>`;
  if (status.phase === 'removing') {
    return wrap('Removing', `<p data-foobar-source-status>Removing foobar history from the library…</p>${buildFoobarProgress(owner)}`);
  }
  if (status.phase === 'failed' || status.error) {
    return wrap('Not read', `<p class="foobar-error" role="alert" data-foobar-source-failure>${escapeHtml(status.error || 'foobar2000 could not be read.')}</p>${status.imported ? '' : actions(remove('Start over', 'refresh'))}`);
  }
  if (isFoobarReading(owner)) return wrap('Reading', `${buildFoobarProgress(owner)}${status.imported || owner.sending ? '' : actions(remove('Cancel'))}`);
  if (status.preview?.songs == null) return '';
  if (status.imported) return wrap('Imported', buildFoobarNumbers(status));
  return wrap('Ready to import', `<p data-foobar-source-status>Nothing has changed in Album Haven yet. Importing adds the new plays, and applies stars and loved songs where you have not set your own.</p>
    ${buildFoobarNumbers(status)}${actions(`${button({ label: owner.busy ? 'Importing…' : 'Import', icon: 'import', variant: 'primary', disabled: locked, attributes: { 'data-foobar-source-import': '1' } })}${remove('Discard')}`)}`);
}

function buildFoobarSyncPart(owner) {
  const status = owner.status;
  const waiting = Number(status.write_back_waiting) || 0;
  const locked = Boolean(owner.busy) || status.can_manage !== true || !status.imported || !status.can_sync || status.phase === 'removing';
  const syncNote = !status.imported ? 'Available once foobar2000 is imported.'
    : !status.can_sync ? 'The file was sent from another computer, so its changes cannot be seen from here.'
      : status.sync_enabled ? 'Album Haven looks into foobar2000 about every minute and adds what is missing here: plays, stars and loved songs. Where you have set stars or a love in Album Haven, yours stay.' : 'Keeps adding what foobar2000 has and Album Haven lacks: plays, stars and loved songs. What you set in Album Haven always wins.';
  const canWrite = !status.imported || status.can_write_back;
  return `<section class="library-settings-section" data-foobar-source-sync>${buildUtilitySectionHeading('Sync')}
    <div class="foobar-setting">${buildGallerySwitchHtml({ id: 'foobar-source-sync', label: 'Sync', checked: status.sync_enabled, disabled: locked })}<p class="foobar-note">${escapeHtml(syncNote)}</p></div>
    <div class="foobar-setting">${window.ButtonComponent.renderCheckbox({ label: 'Backward sync', checked: status.write_back_enabled,
    disabled: locked || !status.sync_enabled || !canWrite, attributes: { 'data-foobar-source-backward': true } })}
      <p class="foobar-note" data-foobar-backward-note>${canWrite
    ? 'Writes what you play in Album Haven from now on into foobar2000: play count, last played and exact time. It writes only while foobar2000 is closed, saves a copy of its database first, and never counts such a play twice.'
    : 'Needs foobar2000\'s own database (metadb.sqlite) on the computer Album Haven runs on.'}${waiting ? ` <span data-foobar-backward-waiting>${foobarCount(waiting)} ${waiting === 1 ? 'play is' : 'plays are'} waiting for foobar2000 to close.</span>` : ''}</p>
      ${status.write_back_error ? `<p class="foobar-error" data-foobar-backward-error>${escapeHtml(status.write_back_error)}</p>` : ''}</div></section>`;
}

function buildFoobarSourceSection() {
  const owner = foobarSourceOwner();
  if (!owner.status) return `<div data-foobar-source>${buildUtilitySectionHeading('Foobar2000')}<p data-foobar-source-status>Loading…</p></div>`;
  const part = (name, html) => `<div data-foobar-part="${name}">${html}</div>`;
  return `<div data-foobar-source>${part('files', buildFoobarFilesPart(owner))}${part('state', buildFoobarStatePart(owner))}${part('sync', buildFoobarSyncPart(owner))}</div>`;
}

function buildFoobarSetupSection() {
  return `<section class="library-settings-section">${buildUtilitySectionHeading('Setup')}
    <div class="foobar-guide-row"><span class="foobar-guide-row__pages" aria-hidden="true"></span>
      <div>${window.ButtonComponent.renderButton({ label: 'Setup instructions', className: 'ui-text-link', attributes: { 'data-foobar-help': '1' } })}
        <p class="foobar-note">Which file to choose, how to make an export, how to back up foobar2000</p></div></div></section>`;
}

const foobarShownParts = new WeakMap();
// Replaces only the parts that changed, so a field being typed in and the page's place stay as they are.
function showFoobarSource() {
  const root = document.querySelector('#utility-modal [data-foobar-source]');
  if (!root) return;
  if (!root.querySelector('[data-foobar-part]')) {
    root.outerHTML = buildFoobarSourceSection();
    return;
  }
  const owner = foobarSourceOwner();
  showFoobarPart(root, 'files', buildFoobarFilesPart(owner));
  showFoobarPart(root, 'state', buildFoobarStatePart(owner));
  showFoobarPart(root, 'sync', buildFoobarSyncPart(owner));
}

function showFoobarPart(root, name, html) {
  const part = root.querySelector(`[data-foobar-part="${name}"]`);
  if (!part || foobarShownParts.get(part) === html) return;
  foobarShownParts.set(part, html);
  part.innerHTML = html;
}

// The page's state, read from the source's row while the page is on screen, and followed while a run works on
// it. `action` posts one of its actions first.
async function loadFoobarSource({ action = '', body = {} } = {}) {
  const owner = foobarSourceOwner();
  const section = () => document.querySelector('#utility-modal [data-foobar-source]');
  clearTimeout(owner.timer);
  // What was asked for is done also when its page is left meanwhile.
  if (!action && !section()) return false;
  if (action) {
    owner.busy = true;
    owner.error = '';
    showFoobarSource();
  }
  let done = false;
  try {
    owner.status = await requestFoobarSource(FOOBAR_SOURCE_PATHS[action] || FOOBAR_SOURCE_PATHS.read, action ? { method: 'POST', body: JSON.stringify(body) } : {});
    if (action === 'choose' || action === 'remove') owner.draft = {};
    done = true;
  } catch (error) {
    owner.error = String(error.message || error);
    owner.status = owner.status || { phase: 'not_chosen', can_manage: false };
  }
  owner.busy = false;
  showFoobarSource();
  const working = isFoobarReading(owner) || owner.status.phase === 'removing';
  if (section()?.offsetParent && (working || Number(owner.status.write_back_waiting))) {
    owner.timer = setTimeout(loadFoobarSource, working ? 1500 : 30000);
  }
  return done;
}

async function requestFoobarSource(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { Accept: 'application/json', ...(typeof options.body === 'string' ? { 'Content-Type': 'application/json' } : {}) } });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) throw new Error(data.error || 'Album Haven could not reach the foobar2000 import.');
  return data;
}

// A page is not told where a chosen file is on disk. Its name, size and a few bytes let the server find the same
// file on its own computer; one it does not have is sent when it is read.
async function chooseFoobarFiles(role, files) {
  const owner = foobarSourceOwner();
  if (!files.length) return;
  owner.error = '';
  owner.busy = true;
  owner.draft = { ...owner.draft, [role]: { files } };
  showFoobarSource();
  try {
    const main = files.find(file => file.name.toLowerCase() === 'metadb.sqlite') || files[0];
    const samples = await Promise.all([0, Math.floor(main.size / 2), Math.max(0, main.size - FOOBAR_SAMPLE_BYTES)].map(async (start) => (
      btoa(String.fromCharCode(...new Uint8Array(await main.slice(start, start + FOOBAR_SAMPLE_BYTES).arrayBuffer()))))));
    const { location } = await requestFoobarSource('/utilities/integrations/foobar/source/locate', {
      method: 'POST', body: JSON.stringify({ name: main.name, size: main.size, samples }) });
    if (location) owner.draft = { ...owner.draft, [role]: { location } };
  } catch (error) {
    owner.error = String(error.message || error);
  }
  owner.busy = false;
  if (owner.error) showFoobarSource();
  else await readFoobarFiles();
}

async function sendFoobarFile(owner, file) {
  owner.sending = { name: file.name, done: 0, total: file.size };
  for (let start = 0; start < Math.max(1, file.size); start += FOOBAR_UPLOAD_PART_BYTES) {
    owner.sending.done = start;
    showFoobarSource();
    await requestFoobarSource(`/utilities/integrations/foobar/source/upload?name=${encodeURIComponent(file.name)}&offset=${start}`, {
      method: 'PUT', body: file.slice(start, start + FOOBAR_UPLOAD_PART_BYTES) });
  }
}

async function readFoobarFiles() {
  const owner = foobarSourceOwner();
  const draft = owner.draft || {};
  const files = Object.keys(FOOBAR_FILES).flatMap(role => draft[role]?.files || []);
  // A file read before and not chosen again is read again with the new one.
  const place = role => draft[role]?.location ?? (draft[role] || owner.status.imported ? '' : owner.status[role]?.location || '');
  const again = Object.keys(FOOBAR_FILES).filter(role => !draft[role] && !owner.status.imported && owner.status[role]?.uploaded)
    // The second database may have come with the first.
    .flatMap(role => (role === 'database' ? ['metadb.sqlite', 'customdb_sqlite.db'] : [owner.status[role].name]));
  const zone = draft.zone ?? owner.status.zone ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  owner.error = '';
  try {
    for (const file of files) await sendFoobarFile(owner, file);
  } catch (error) {
    owner.error = String(error.message || error);
    return;
  } finally {
    owner.sending = null;
    showFoobarSource();
  }
  await loadFoobarSource({ action: 'choose', body: {
    database: place('database'), statistics: place('statistics'), zone, uploads: [...files.map(file => file.name), ...again] } });
}

// A typed path or another time zone is read as soon as the field is left or Enter is pressed.
function handleFoobarSourceChange(event) {
  const name = event.target.getAttribute?.('data-foobar-source-field');
  if (!name) return false;
  const owner = foobarSourceOwner();
  const known = name === 'zone' ? owner.status.zone : owner.status[name]?.location;
  const typed = name === 'zone' ? owner.draft?.zone?.trim() : owner.draft?.[name]?.location;
  const chosen = role => owner.draft?.[role] || owner.status[role];
  if (typed && typed !== known && (chosen('database') || chosen('statistics'))) void readFoobarFiles();
  return true;
}

// Keeps what is typed. True when the field is one of this page's.
function handleFoobarSourceInput(event) {
  const name = event.target.getAttribute?.('data-foobar-source-field');
  if (!name) return false;
  const owner = foobarSourceOwner();
  const value = event.target.value;
  owner.draft = { ...owner.draft, [name]: name === 'zone' ? value : value.trim() ? { location: value } : undefined };
  return true;
}

async function handleFoobarSourceClick(event) {
  const target = event.target;
  const owner = foobarSourceOwner();
  const role = target.closest('[data-foobar-source-browse]')?.getAttribute('data-foobar-source-browse');
  const sync = target.closest('#foobar-source-sync');
  const backward = target.closest('[data-foobar-source-backward]');
  if (role) {
    const input = target.closest('[data-foobar-file]').querySelector('[data-foobar-source-file]');
    input.onchange = () => { void chooseFoobarFiles(role, [...input.files]); };
    input.click();
  } else if (target.closest('[data-foobar-source-import]')) await loadFoobarSource({ action: 'import' });
  else if (target.closest('[data-foobar-missing]')) openFoobarMissingSongs();
  // Only the chosen files are forgotten: everything imported stays, so nothing is asked.
  else if (target.closest('[data-foobar-source-disconnect]')) await loadFoobarSource({ action: 'remove', body: { connection_only: true } });
  else if (target.closest('[data-foobar-source-remove]')) {
    // A preview holds nothing of the account's yet; an import does.
    if (!owner.status?.imported || await showAppConfirmDialog({
      title: 'Remove foobar2000 history?',
      message: FOOBAR_REMOVE_HISTORY_MESSAGE,
      cancelLabel: 'Cancel',
      acceptLabel: 'Remove history',
      danger: true,
    })) await loadFoobarSource({ action: 'remove' });
  } else if (sync) await loadFoobarSource({ action: 'sync', body: { sync_enabled: sync.getAttribute('aria-checked') !== 'true' } });
  else if (backward) await loadFoobarSource({ action: 'sync', body: { write_back_enabled: backward.checked } });
}

// The foobar2000 songs the library does not have are one entry of Problematic Files, which reads its list itself.
const FOOBAR_MISSING_KEY = 'foobar-missing';

function openFoobarMissingSongs() {
  state.utility.selectedProblemFilters = [];
  state.utility.selectedProblematicKey = FOOBAR_MISSING_KEY;
  state.utility.deferProblematicAutoSelection = false;
  setUtilityActiveTab('problematic-files');
  openUtilityModal({ resetSearch: true, resetSelection: false });
}

function buildFoobarMissingDetail(item) {
  const held = item.foobar_songs;
  if (item.foobar_songs_failed) return buildOnPageAlertHtml({ severity: 'error', title: 'Songs unavailable', message: 'Unable to load the foobar2000 songs that were not found.' });
  const cell = value => escapeHtml(String(value ?? ''));
  return `<div class="utility-detail-header"><div class="utility-detail-summary">
      <h3 class="utility-detail-title">${escapeHtml(item.name)}</h3>
      <div class="utility-detail-meta">${foobarCount(item.song_count)} songs foobar2000 has plays or stars for, with no file in your library</div></div></div>
    <div class="utility-album-problem-labels">${buildAlertLabelHtml({ severity: 'warning', message: item.problem_reasons[0] })}</div>
    ${held ? buildCompactDataTable({
    id: 'foobar-missing-songs', ariaLabel: 'foobar2000 songs not found in your library', columns: 'minmax(0, 1fr) 56px 56px',
    columnsConfig: [{ key: 'song', label: 'Song' }, { key: 'plays', label: 'Plays' }, { key: 'stars', label: 'Stars' }],
    rows: held.map((song, index) => ({ key: String(index), cells: {
      song: `<div class="foobar-missing-song"><strong>${cell(song.title)}</strong><small>${cell(song.detail)}</small></div>`,
      plays: foobarCount(song.plays), stars: cell(song.rating) } })),
  }) : '<div class="utility-empty-state">Loading songs…</div>'}`;
}

async function loadFoobarMissingSongs(item) {
  if (item.foobar_songs_loading) return;
  item.foobar_songs_loading = true;
  try {
    item.foobar_songs = (await requestFoobarSource('/utilities/integrations/foobar/source/missing')).songs;
  } catch {
    item.foobar_songs_failed = true;
  }
  item.foobar_songs_loading = false;
  renderProblematicFiles({ preserveProblematicTree: true });
}

const FOOBAR_ASSET_PATH = '/utilities/integrations/foobar/assets/';

// The guide and its reference files share one window: a file opens in place of the guide, and Back returns.
async function openUtilityFoobarGuide() {
  const utility = state.utility;
  const { activeTab, selectedIntegrationKey } = utility;
  const modal = typeof document === 'undefined' ? null : document.getElementById?.('utility-modal');
  try {
    const response = await fetch('/utilities/integrations/foobar/help', { headers: { Accept: 'application/json' } });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Unable to load setup instructions.');
    if (state.utility !== utility || utility.activeTab !== activeTab || utility.selectedIntegrationKey !== selectedIntegrationKey || modal?.hidden) return false;
    const assets = (data.reference_assets || []).filter(asset => String(asset.view_url || '').startsWith(FOOBAR_ASSET_PATH));
    const guide = buildFoobarGuideHtml(data.sections || [], assets);
    let unmount = () => {};
    return await showAppFormDialog({
      title: 'Foobar2000 setup instructions', mode: 'reading', contentHtml: guide,
      onMount: (content, dialog) => { unmount = mountFoobarGuide(content, dialog, guide, assets); },
      onClose: () => unmount(),
    });
  } catch (error) {
    if (state.utility === utility) showToast(error.message || 'Unable to load setup instructions.', 'error');
    return false;
  }
}

function buildFoobarGuideHtml(sections, assets) {
  const chapters = sections.map(section => `<section class="foobar-guide__chapter"><h4>${escapeHtml(section.title)}</h4><div class="settings-guide-copy">${formatUtilityGuideMarkdown(section.body_markdown)}</div></section>`).join('');
  // A row is not a control: its title is the link that opens the file.
  const files = assets.map(asset => `<li class="foobar-guide-file">
      ${window.ButtonComponent.renderIconSvg('copy', { className: 'action-button__icon foobar-guide-file__icon' })}<span>${window.ButtonComponent.renderButton({ label: asset.title, className: 'ui-text-link', attributes: { 'data-foobar-asset': asset.view_url } })}<small>${escapeHtml(asset.description)}</small></span><code>${escapeHtml(asset.filename)}</code></li>`).join('');
  return `<article class="settings-reading-guide foobar-guide" tabindex="0" aria-label="Foobar2000 setup instructions">${chapters}${files ? `<section class="foobar-guide__chapter"><h4>Reference files</h4><ul class="foobar-guide__files">${files}</ul></section>` : ''}</article>`;
}

// A file's view has no header of its own: the window's title row turns into Back, the file's name and Copy.
// Returns what to call when the window closes.
function mountFoobarGuide(content, dialog, guide, assets) {
  let place = 0;
  let shown = 0;
  let text = '';
  const buttons = window.ButtonComponent;
  // The title row is outside the content, so the window itself hears the clicks.
  const panel = content.closest?.('.confirm-modal-dialog') || content;
  const scroller = () => content.querySelector('.foobar-guide')?.closest('.confirm-modal-dialog');
  const back = () => {
    shown += 1;
    dialog?.setHeader();
    content.innerHTML = guide;
    if (scroller()) scroller().scrollTop = place;
  };
  const showFile = async (url) => {
    const asset = assets.find(item => item.view_url === url);
    if (!asset) return;
    const request = shown += 1;
    place = scroller()?.scrollTop || 0;
    const frame = body => `<article class="foobar-guide foobar-guide-reader" aria-label="${escapeHtml(asset.title)}">${body}</article>`;
    dialog?.setHeader({
      title: asset.filename,
      leadingHtml: buttons.renderActionButton({ icon: 'back', ariaLabel: 'Back to the instructions', title: 'Back to the instructions', presentation: 'bare', attributes: { 'data-foobar-asset-back': '1' } }),
      trailingHtml: buttons.renderButton({ label: 'Copy', icon: 'copy', quiet: true, disabled: true, attributes: { 'data-foobar-asset-copy': '1' } }),
    });
    content.innerHTML = frame('<p class="foobar-note">Loading…</p>');
    if (scroller()) scroller().scrollTop = 0;
    try {
      const response = await fetch(`/utilities/integrations/foobar/assets/${asset.view_url.slice(FOOBAR_ASSET_PATH.length)}`);
      if (!response.ok) throw new Error();
      const loaded = await response.text();
      if (request !== shown) return;
      text = loaded;
      content.innerHTML = frame(`<pre tabindex="0"><code>${escapeHtml(text)}</code></pre>`);
      buttons.setDisabled(panel.querySelector('[data-foobar-asset-copy]'), false);
    } catch {
      if (request === shown) content.innerHTML = frame('<p class="foobar-error" role="alert">This file could not be loaded.</p>');
    }
  };
  // The window is shared with every other form: once this one closes, its click owner does nothing.
  let open = true;
  panel.onclick = async (event) => {
    if (!open) return;
    const link = event.target.closest(`a[href^="${FOOBAR_ASSET_PATH}"]`);
    const url = link?.getAttribute('href') || event.target.closest('[data-foobar-asset]')?.dataset.foobarAsset;
    if (url) {
      event.preventDefault();
      await showFile(url);
    } else if (event.target.closest('[data-foobar-asset-back]')) back();
    else if (event.target.closest('[data-foobar-asset-copy]')) {
      const button = event.target.closest('[data-foobar-asset-copy]');
      const copied = await copyFoobarText(text, content.querySelector('pre'));
      button.querySelector('.ui-button__content').textContent = copied ? 'Copied' : 'Press Ctrl+C';
    }
  };
  return () => { open = false; };
}

// Without a secure address the browser has no clipboard for pages: the text is selected, for its own copy command.
async function copyFoobarText(text, shown) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    getSelection().selectAllChildren(shown);
    return document.execCommand('copy');
  }
}
