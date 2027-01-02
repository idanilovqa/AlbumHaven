// MusicBrainz data corrections and Settings → Edits Queue (Delivery 2, S4).
// Problematic Files shows an album's "Data Correction Needed" label and
// its changes. Trivial ones apply to the display automatically ("Applied automatically", Undo); the rest wait
// for approval. The library's Data Corrections setting decides what Write to files writes: Display only the
// approved changes alone; Write in tags the automatic ones too.
const MUSICBRAINZ_DATA_CORRECTION_LABEL = 'Data Correction Needed';
// The Edits Queue is one page: each kind is a section listing its changes waiting for approval, then those applied
// automatically, each row showing its own state. A row keeps the server
// section it belongs to (`section`), which its decisions name.
const EDITS_QUEUE_SECTIONS = ['review', 'applied'];
const EDITS_QUEUE_LOADING_TEXT = 'Loading the Edits Queue…';
const editsQueue = { view: 'grouped', kinds: null, sections: {}, pages: {}, writeCount: 0,
  selected: new Set(), selection: null, settings: null, loading: null, outdated: false, failed: false,
  // What holds buttons while a change is on its way: the controls ('controls'), the controls and every row's ('queue'),
  // or only the changes a decision names, by their ids.
  busy: '', waiting: new Set(), countsAsked: 0, drawn: null, updateWaits: false,
  // The albums whose track order row is opened to its moves: a row drawn again stays open.
  deciding: null, collapsed: new Set(), lists: new Map(), pageReads: new Map(), unread: null, inView: new Set(), filled: new Set(), filling: false,
  target: null, finding: null, found: null, flatReady: false,
  // The page reads the user asked for (read before the others), and the ones that failed twice.
  asked: new Set(), unreadable: new Set(),
  // The search box: what the listed changes were asked with, the kinds closed during this search, and whether the
  // search found more changes than it reads.
  query: '', searchCollapsed: new Set(), partial: false, searchTimer: null, searchBox: null,
  // The filter (edits-queue-filter.js): the chosen states and kinds, "Selected", the server's choices and whether it
  // has counted the changes by state, and the menu's numbers or what it says without them.
  filter: { states: [], kinds: [] }, onlySelected: false, choices: [], statesReady: false, filterCounts: null, filterNote: '' };

// Albums listed only for a correction show only under the "Data Correction
// Needed" filter; true shows them by default.
const MUSICBRAINZ_CORRECTION_ROWS_SHOWN_BY_DEFAULT = false;

function isMusicBrainzCorrectionProblem(item) {
  return item?.entity_kind === 'musicbrainz_correction';
}

function musicBrainzCorrectionRowsWanted(selectedFilters = state.utility.selectedProblemFilters || []) {
  const normalize = typeof normalizeProblemFilterReason === 'function' ? normalizeProblemFilterReason : (reason) => reason;
  return MUSICBRAINZ_CORRECTION_ROWS_SHOWN_BY_DEFAULT
    || selectedFilters.some((reason) => normalize(reason) === normalize(MUSICBRAINZ_DATA_CORRECTION_LABEL));
}

function isMusicBrainzCorrectionRowShown(item, selectedFilters = state.utility.selectedProblemFilters || []) {
  return !isMusicBrainzCorrectionProblem(item) || musicBrainzCorrectionRowsWanted(selectedFilters);
}

// Albums listed only for a correction are not in the Problematic Files response; they come
// in pages from /api/musicbrainz/corrections/albums once they are wanted, the next page as
// the list scrolls near its end. They are a list source of their own, so a page, a restarted
// cursor or a refresh of the paged Problematic Files list neither drops nor waits for them.
// A reloaded list (a new summary request) reads page 1 again and replaces them when it answers.
const MUSICBRAINZ_CORRECTION_PAGE_SIZE = 100;
const MUSICBRAINZ_CORRECTION_PAGE_AHEAD = 20;
const musicBrainzCorrectionPages = { items: [], nextOffset: 0, nextAfter: '', loading: null, token: 0, failed: null, shown: null,
  readRows: 0, keepsRows: false, count: null, query: '' };

// The search the rows are read for: the search box's text once Problematic Files' own search for it has answered (it
// waits for a pause in the typing); null until then.
const musicBrainzCorrectionSearch = () => (state.utility.problematicServerSearchPendingQuery ? null
  : String(state.utility.searchQuery || '').trim());

function syncMusicBrainzCorrectionRows() {
  const pages = musicBrainzCorrectionPages;
  const query = musicBrainzCorrectionSearch();
  if (query === null) return;
  // Another search: the server lists the albums it finds from the first page on.
  if (pages.query !== query) {
    Object.assign(pages, { query, items: [], nextOffset: 0, nextAfter: '', readRows: 0, keepsRows: false, failed: null });
  }
  // The list last read, not one being read: that one's count of these albums is not known yet.
  const token = Number(state.utility.problematicListToken || 0);
  if (pages.token !== token && !pages.loading) {
    // A background refresh (another album changed) reads the pages again only when the number of albums needing a
    // correction moved; else only the open one.
    const background = Number(state.utility.problematicBackgroundSince) || 0;
    const count = Number(state.utility.musicBrainzCorrectionAlbumCount || 0);
    pages.keepsRows = background > 0 && pages.token >= background - 1;
    pages.token = token;
    if (pages.keepsRows && pages.items.length && pages.count === count) rereadShownMusicBrainzCorrection(pages.items);
    else pages.nextOffset = 0;
    pages.count = count;
  }
  if (pages.nextOffset === 0) void loadNextMusicBrainzCorrectionPage();
}

function loadMoreMusicBrainzCorrectionRows(renderedEnd, count) {
  if (renderedEnd >= count - MUSICBRAINZ_CORRECTION_PAGE_AHEAD) void loadNextMusicBrainzCorrectionPage();
}

// The correction-only rows as a list source: an album the list already shows keeps its own
// row, labelled. The same array is returned while its inputs are unchanged.
function musicBrainzCorrectionListItems() {
  const pages = musicBrainzCorrectionPages;
  if (!pages.items.length) return pages.items;
  const listed = state.utility.problematicFiles || [];
  const found = state.utility.problematicServerSearchItems || [];
  const shown = pages.shown;
  if (shown && shown.items === pages.items && shown.listed === listed && shown.listedLength === listed.length
      && shown.found === found && shown.foundLength === found.length) return shown.rows;
  const keys = new Set([...listed, ...found].map((item) => item?.musicbrainz_correction?.album_key || '').filter(Boolean));
  const rows = keys.size ? pages.items.filter((row) => !keys.has(row.musicbrainz_correction?.album_key)) : pages.items;
  pages.shown = { items: pages.items, listed, listedLength: listed.length, found, foundLength: found.length, rows };
  return rows;
}

// An album that no longer needs its correction leaves the list and its count.
function removeMusicBrainzCorrectionListItem(albumKey) {
  const pages = musicBrainzCorrectionPages;
  const left = pages.items.findIndex((item) => item.musicbrainz_correction?.album_key === albumKey);
  if (left < 0) return;
  const items = pages.items.filter((_item, index) => index !== left);
  if (left < pages.readRows) pages.readRows -= 1;
  pages.items = items;
  state.utility.musicBrainzCorrectionAlbumCount = Math.max(0, Number(state.utility.musicBrainzCorrectionAlbumCount || 0) - 1);
}

// The rows with a page just read. A list read again behind an unchanged view (keepsRows) keeps the rows after the
// page's last album until their own page is read: dropped, a search emptied and refilled at every refresh. A row
// that showed its changes keeps them, and the open one's are read again behind them.
function mergeMusicBrainzCorrectionPage(page, { first, more }) {
  const pages = musicBrainzCorrectionPages;
  const read = first ? [] : pages.items.slice(0, pages.readRows);
  const before = first ? pages.items : pages.items.slice(pages.readRows);
  const shown = new Map(before.map((row, index) => [row.key, { row, index }]));
  const lastRead = Math.max(-1, ...page.map((item) => shown.get(item.key)?.index ?? -1));
  const listed = new Set(page.map((item) => item.key));
  const rows = page.map((item) => {
    const row = pages.keepsRows ? shown.get(item.key)?.row : null;
    return row?.musicbrainz_correction?.corrections ? { ...row, ...item, musicbrainz_correction_loading: null,
      musicbrainz_correction: { ...item.musicbrainz_correction, ...row.musicbrainz_correction } } : item;
  });
  const later = pages.keepsRows && more ? before.slice(lastRead + 1).filter((row) => !listed.has(row.key)) : [];
  pages.items = [...read, ...rows, ...later];
  pages.readRows = read.length + rows.length;
  rereadShownMusicBrainzCorrection(rows);
}

function rereadShownMusicBrainzCorrection(rows) {
  const open = rows.find((row) => row.key === state.utility.selectedProblematicKey);
  if (open?.musicbrainz_correction?.corrections) void loadMusicBrainzCorrectionDetail(open);
}

function loadNextMusicBrainzCorrectionPage() {
  const pages = musicBrainzCorrectionPages;
  // A page that failed waits for the next reload; the render its failure causes never asks again.
  // While the search box's text is not yet searched for, the emptied list asks for nothing of the search before.
  if (pages.loading || pages.nextOffset === null || pages.failed === pages.token
      || musicBrainzCorrectionSearch() !== pages.query
      || !musicBrainzCorrectionRowsWanted() || !(Number(state.utility.musicBrainzCorrectionAlbumCount) > 0)) {
    return pages.loading || Promise.resolve(false);
  }
  const offset = pages.nextOffset;
  const { token, query } = pages;
  // The next page is read by key, after this one's last album.
  const after = offset && pages.nextAfter ? `&after=${encodeURIComponent(pages.nextAfter)}` : '';
  pages.loading = fetch(`/api/musicbrainz/corrections/albums?offset=${offset}&limit=${MUSICBRAINZ_CORRECTION_PAGE_SIZE}${after}${
    query ? `&query=${encodeURIComponent(query)}` : ''}`,
    { headers: { Accept: 'application/json' } })
    .then(async (response) => {
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !Array.isArray(payload.items)) throw new Error('unavailable');
      // The search changed meanwhile: its own first page follows.
      if (pages.query !== query) return false;
      pages.failed = null;
      mergeMusicBrainzCorrectionPage(payload.items, { first: offset === 0, more: payload.next_offset != null });
      pages.nextOffset = payload.next_offset ?? null;
      pages.nextAfter = payload.next_after || '';
      return true;
    })
    .catch(() => {
      if (pages.query === query) pages.failed = token;
      return false;
    })
    .finally(() => {
      pages.loading = null;
      if (state.utility.activeTab === 'problematic-files') renderProblematicFiles({ preserveProblematicTree: true });
    });
  return pages.loading;
}

function canReviewMusicBrainzCorrections() {
  return window.AlbumHavenCapabilities?.allows?.('library.metadata_matches.review') === true;
}

// The kinds and how they are named.
const MUSICBRAINZ_CORRECTION_KINDS = Object.freeze({
  case: 'Case only', spacing: 'Spacing only', case_spacing: 'Case and spacing', punctuation: 'Punctuation and symbols',
  accents: 'Accents', small_edit: 'Small edit (2 letters or fewer)', edition_suffix: 'Edition or version suffix',
  track_title: 'Track title: substantial change', album_title: 'Album title: substantial change',
  track_artist_renamed: 'Track artist: a different name', track_artist_joined: 'Track artist: featured or joined credit',
  album_artist_renamed: 'Album artist: a different name', album_artist_joined: 'Album artist: featured or joined credit',
  leading_the: 'Artist: a leading "The"', placeholder: 'Placeholder filled in', sequence_title: 'Title from the track list',
  disc_split: 'Disc of a split album', bonus_disc: 'Bonus disc of the edition', original_year: 'Original release year',
  // Another album of the library that is a later disc of this album's edition.
  bonus_disc_of_album: 'Bonus disc joined to its album',
  // One proposal per album, decided from any of its rows.
  track_order: 'MBID: Track order differs',
  disc_missing: 'Disc number missing',
  part_number: 'Part number named',
  disc_track_number: 'Track number on its disc',
  suite_part: 'Part of a suite',
  // One row per album of an artist the matcher confirmed under another name.
  artist_rename: 'Artist renamed',
  // A file with no audio: its track is deleted once approved and written, never automatically.
  broken_file: 'Broken files',
  // A track whose file sits in another album's folder: moved to its release's own folder once the user names where.
  release_folder: 'Track from a release you don\'t have', album_folder: 'Album in multiple folders',
  // An album held as one file of its whole release, approved from its Split: a split (MP3, disc image), else a CUE sheet.
  one_file_cue: 'Album in one file: CUE sheet', one_file_split: 'Album in one file: split suggested',
  // An album whose songs are separate files in a rare lossless format, approved from its Convert dialog.
  files_convert: 'Album in a rare lossless format: conversion suggested',
  // The release an album's songs are on by their sound.
  sound_release: soundLookupText('sound_release'),
  whole_album: 'Whole albums to review',
  // A loose track's own change, listed by the track: it has no album to hang on.
  loose_track: 'Loose Tracks',
  other_tags: 'Other tags',
});
const MUSICBRAINZ_ROW_STATES = Object.freeze({
  applied: 'Applied', written: 'Written', finished: 'Applied', undone: 'Undone', approved: 'Approved',
  pending: 'Waiting for approval' });

// Where an album's proposals came from: MusicBrainz, or Discogs where MusicBrainz has no release.
function musicBrainzCorrectionSource(rows) {
  return rows.some((row) => row.source === 'discogs') ? 'Discogs' : 'MusicBrainz';
}

function describeMusicBrainzCorrection(correction, source = 'MusicBrainz') {
  const auto = Number(correction.auto_count || 0);
  const review = Number(correction.review_count || 0);
  const approved = Number(correction.approved_count || 0);
  if (correction.review_whole) {
    return `Many titles differ from ${source}, so nothing was applied automatically: review the whole album in Settings → Edits Queue.`;
  }
  return [
    auto ? `${auto} change${auto === 1 ? ' was' : 's were'} applied automatically ${correction.writes_automatic
      ? `and wait${auto === 1 ? 's' : ''} to be written to your files (Write in tags).`
      : '(display only; your files are unchanged).'}` : '',
    review ? `${review} change${review === 1 ? ' waits' : 's wait'} for your approval in Settings → Edits Queue.` : '',
    approved ? `${approved} approved change${approved === 1 ? ' waits' : 's wait'} to be written to your files.` : '',
  ].filter(Boolean).join(' ');
}

function buildMusicBrainzCorrectionTableHtml(rows, id = 'musicbrainz-data-correction') {
  return buildUtilityCompactTable({
    id,
    ariaLabel: 'Data correction',
    columns: 'minmax(140px,.8fr) minmax(160px,1fr) minmax(160px,1fr) minmax(110px,.6fr)',
    columnsConfig: [
      { key: 'tag', label: 'Tag' }, { key: 'now', label: 'In your files' }, { key: 'mb', label: musicBrainzCorrectionSource(rows) },
      { key: 'state', label: 'Status' },
    ],
    headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline', selection: 'none',
    rows: rows.map((row, index) => ({
      key: `${row.field}-${row.disc_number}-${row.track_number}-${index}`,
      cells: {
        tag: escapeHtml(row.label),
        now: escapeHtml(row.current_value),
        mb: buildAlertLabelHtml({ severity: 'info', message: row.proposed_value, wrap: true }),
        state: escapeHtml(MUSICBRAINZ_ROW_STATES[row.state] || ''),
      },
    })),
  });
}

// What happened, and the rows; with ``heading`` (an entry listed for its correction alone) under the label and the
// section title. A listed album shows the label up top with its other labels (buildMusicBrainzLabelRowHtml).
// Problematic Files has no action of its own: changes apply automatically or wait in Settings → Edits Queue.
function buildMusicBrainzCorrectionHtml(album, { heading = false } = {}) {
  const correction = album.musicbrainz_correction;
  const rows = Array.isArray(correction?.corrections) ? correction.corrections : [];
  if (!rows.length) return '';
  // An undone change is listed with its row Undone, and counts as neither applied nor waiting.
  const shown = rows.filter((row) => row.state !== 'undone');
  // An approved name reads applied, as the app shows it; both wait for Write to files.
  const approved = (row) => row.mode === 'review' && (row.state === 'approved' || row.state === 'applied');
  const summary = { ...correction, auto_count: shown.filter((row) => row.mode === 'auto').length,
    review_count: shown.filter((row) => row.mode === 'review' && !approved(row)).length,
    approved_count: shown.filter(approved).length };
  return `${heading ? `<div class="utility-album-problem-labels">${buildAlertLabelHtml({ severity: 'warning', message: MUSICBRAINZ_DATA_CORRECTION_LABEL })}</div>
    <h4 class="utility-detail-section-title">Detected problems</h4>` : ''}
    <p class="utility-detail-meta">${escapeHtml(describeMusicBrainzCorrection(summary, musicBrainzCorrectionSource(rows)))}</p>
    <div class="utility-detected-table">${buildMusicBrainzCorrectionTableHtml(rows)}</div>
    ${buildProblematicCorrectionActionsHtml(album)}`;
}

// An album listed only because it needs a correction: the row's facts, then its stored rows,
// loaded when it is opened.
function buildMusicBrainzCorrectionProblemDetail(item) {
  if (item.musicbrainz_correction_failed) {
    return buildOnPageAlertHtml({ severity: 'error', title: 'Album details unavailable', message: 'Unable to load this data correction.' });
  }
  if (!Array.isArray(item.musicbrainz_correction?.corrections)) {
    return '<div class="utility-empty-state">Loading the data correction…</div>';
  }
  const title = String(item.name || 'Unknown Album');
  return `${buildUtilityAlbumDetailHeaderHtml({
    cover: buildUtilityAlbumArtbox(item, { label: `Album cover for ${title}`, interactive: true }),
    title, artist: item.album_artist || 'Unknown Artist', year: item.year,
  })}
    ${buildMusicBrainzCorrectionHtml(item, { heading: true })}`;
}

async function loadMusicBrainzCorrectionDetail(item, { changed = false } = {}) {
  if (!isMusicBrainzCorrectionProblem(item)) return;
  if (item.musicbrainz_correction_loading) {
    // A read already out can hold the rows from before the change just made.
    if (!changed) return;
    await item.musicbrainz_correction_loading;
  }
  item.musicbrainz_correction_loading = readMusicBrainzCorrectionDetail(item);
  await item.musicbrainz_correction_loading;
  if (state.utility.activeTab === 'problematic-files') renderProblematicFiles({ preserveProblematicTree: true });
}

async function readMusicBrainzCorrectionDetail(item) {
  try {
    const response = await fetch(`/api/musicbrainz/corrections?album_key=${encodeURIComponent(item.musicbrainz_correction.album_key)}`,
      { headers: { Accept: 'application/json' } });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload?.correction) throw new Error('unavailable');
    Object.assign(item, { musicbrainz_correction: { ...item.musicbrainz_correction, ...payload.correction },
      musicbrainz_correction_failed: false });
  } catch {
    // Rows already shown stay when reading them again fails.
    item.musicbrainz_correction_failed = !item.musicbrainz_correction?.corrections;
  } finally {
    item.musicbrainz_correction_loading = null;
  }
}

function formatEditsQueueTime(value) {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return '';
  const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return date.toDateString() === new Date().toDateString()
    ? `today ${time}` : date.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}

// Data Correction: a table per kind under the track table's section headers. Each row
// names its artist, album and track, the Change cell old → new. Rows are decided one by one, as a selection (hold a
// row, then click others, as in the track tables), or all at once. An approved row waits, its Approve solid, until
// Write to files writes it.
const EDITS_QUEUE_ROW_KEYS = ['album_key', 'field', 'disc_number', 'track_number', 'current_value', 'proposed_value'];
// A finished split or conversion, or a written tag, may stand beside the same change suggested again (its old file or
// its old tag came back).
const editsQueueRowId = (row) => `${row.state === 'finished' ? 'finished:' : row.undo_ref ? 'written:' : ''}${
  JSON.stringify(EDITS_QUEUE_ROW_KEYS.map((key) => row[key]))}`;
const EDITS_QUEUE_FIELDS = { album: 'Album title', album_artist: 'Album artist', title: 'Title', artist: 'Artist',
  disc_number: 'Disc number', disc_total: 'Disc total', track_number: 'Track number', year: 'Year', disc_subtitle: 'Disc name',
  total_discs: 'Disc total', genre: 'Genre', folder: 'Folder', cue: 'CUE sheet',
  cue_replace: 'Replace CUE sheet', split: 'File', convert: 'Files', bonus_disc: 'Bonus disc', release: 'Release' };
// A field's name as rows show it; a field without a name of its own reads as words, never as its key.
const editsQueueFieldLabel = (field) => EDITS_QUEUE_FIELDS[field]
  || String(field || '').replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase());

// A kind's pages, waiting for approval first, and their rows.
const editsQueueKindPages = (group) => (group.sections || [])
  .map((section) => editsQueue.pages[`${section}:${group.kind}`]).filter(Boolean);
const editsQueueKindRows = (group) => editsQueueKindPages(group).flatMap((page) => page.rows);

// The Flat view's own page: every kind's changes in the stored order, read from the top without a gap. While that
// order is being stored, and for a search, Flat sorts the rows the kinds have loaded.
const EDITS_QUEUE_FLAT_PAGE = 'flat:all';
const editsQueueReadsFlat = () => editsQueue.view === 'flat' && editsQueue.flatReady && !editsQueue.query;
const editsQueueFlatPage = () => (editsQueueReadsFlat() ? editsQueue.pages[EDITS_QUEUE_FLAT_PAGE] || null : null);
const editsQueueDeviceRows = () => (editsQueue.sections[EDITS_QUEUE_DEVICE] || [])
  .flatMap((group) => editsQueue.pages[`${EDITS_QUEUE_DEVICE}:${group.kind}`]?.rows || []);

function editsQueueListedRows() {
  const flat = editsQueueFlatPage();
  if (flat) return [...flat.rows, ...editsQueueDeviceRows()];
  return (editsQueue.kinds || []).flatMap(editsQueueKindRows);
}

// One shown row per change: the same change on several tracks of an album is one row,
// "all 12 tracks" when it is every track, else "tracks 1–6" for a run; its decisions decide every track's row.
function editsQueueTrackRange(numbers) {
  const runs = [];
  for (const number of numbers) {
    const last = runs[runs.length - 1];
    if (last && number === last[1] + 1) last[1] = number;
    else runs.push([number, number]);
  }
  return runs.map(([from, to]) => (from === to ? `${from}` : `${from}–${to}`)).join(', ');
}

function editsQueueShownRows(rows) {
  const shown = [];
  const groups = new Map();
  // Joined only while the album artist's own row still stands with its tracks'.
  const change = (row) => JSON.stringify([row.album_key, 'artists', row.current_value, row.proposed_value, row.state,
    row.section, row.save_id]);
  const albumArtists = new Set(rows.filter((row) => row.artists_joined && row.field === 'album_artist').map(change));
  const joined = (row) => Boolean(row.artists_joined) && albumArtists.has(change(row));
  // An album's title and the edition changing with it are decided together: one row while they stand alike. A save
  // still on this device lists its fields apart.
  const titleChange = (row) => (row.track_number || row.save_id || !EDITS_QUEUE_TITLE_FIELDS.includes(row.field) ? ''
    : JSON.stringify([row.album_key, row.state, row.section]));
  const editions = new Map(rows.filter((row) => row.field === 'edition' && titleChange(row)).map((row) => [titleChange(row), row]));
  const titled = new Set(rows.filter((row) => row.field === 'album' && editions.has(titleChange(row))).map(titleChange));
  for (const row of rows) {
    if (titled.has(titleChange(row))) {
      const edition = editions.get(titleChange(row));
      if (row !== edition) {
        shown.push({ ...row, members: [row, edition], fieldLabel: 'Album title and edition',
          edition_change: { from: edition.current_value, to: edition.proposed_value } });
      }
      continue;
    }
    // An album's album artist and every track's artist changing alike are one row (the server joins them): its
    // buttons decide them all.
    if (!row.track_number && !joined(row)) {
      shown.push({ ...row, members: [row] });
      continue;
    }
    // An album's track order is one change: all its moves are one row.
    const key = row.kind === 'track_order' ? JSON.stringify([row.album_key, row.kind])
      : joined(row) ? change(row)
      : JSON.stringify([row.album_key, row.kind, row.field, row.disc_number, row.current_value, row.proposed_value, row.state,
        row.section, row.save_id]);
    if (!groups.has(key)) {
      const group = { ...row, members: [] };
      groups.set(key, group);
      shown.push(group);
    }
    groups.get(key).members.push(row);
  }
  return shown.map((row) => {
    if (row.members.length === 1 && row.kind !== 'track_order') return { ...row, id: row.members[0].id };
    if (row.edition_change) return { ...row, id: `tracks:${row.members.map((member) => member.id).join('|')}` };
    if (joined(row)) {
      const tracks = row.members.filter((member) => member.field === 'artist').length;
      return { ...row, id: `tracks:${row.members.map((member) => member.id).join('|')}`, fieldLabel: 'Artist and album artist',
        tracksLabel: tracks === 1 ? '1 track' : `all ${tracks} tracks` };
    }
    const numbers = [...new Set(row.members.map((member) => Number(member.track_number)))].sort((a, b) => a - b);
    const tracks = Number(row.track_count) === numbers.length ? `all ${numbers.length} tracks` : `tracks ${editsQueueTrackRange(numbers)}`;
    return { ...row, id: `tracks:${row.members.map((member) => member.id).join('|')}`, tracksLabel: tracks };
  });
}

function editsQueueShownListedRows() {
  if (editsQueueFlatPage()) return editsQueueShownRows(editsQueueListedRows());
  return (editsQueue.kinds || []).flatMap((group) => editsQueueShownRows(editsQueueKindRows(group)));
}

function editsQueueSelectedRows() {
  return editsQueueShownListedRows().filter((row) => editsQueue.selected.has(row.id)).flatMap((row) => row.members);
}

// A kind's changes after the last page read of a section: selected as one, by its key, when a range passes over them.
// How many they are is known from the kind's count, so selecting them reads nothing. Null once all are read.
const editsQueueRestKey = (section, kind) => `rest:${section}:${kind}`;

function editsQueueRest(section, kind) {
  const page = editsQueue.pages[`${section}:${kind}`];
  if (!EDITS_QUEUE_SECTIONS.includes(section) || (page && !page.outdated && page.nextAfter === null)) return null;
  const listed = (editsQueue.sections[section] || []).find((group) => group.kind === kind);
  // A change stored since the counts were read is in none of them.
  const before = (page?.rows || []).filter((row) => !row.late).length;
  return { key: editsQueueRestKey(section, kind), section, kind, after: page?.nextAfter ?? null,
    changes: Math.max(0, Number(listed?.rows || 0) - before) };
}

function editsQueueSelectedRests() {
  return (editsQueue.kinds || []).flatMap((group) => group.sections.map((section) => (
    editsQueue.selected.has(editsQueueRestKey(section, group.kind)) ? editsQueueRest(section, group.kind) : null))).filter(Boolean);
}

// The folder a folder row's files go to or, for a found track, the one to hold its album folder: the one the user
// named, else the album's own; none while the box holds a refused one. Without one nothing would move, so the row is not
// approved until a folder is named.
const editsQueueMoveFolder = (row) => (row.move_error ? '' : row.move_parent || row.move_home || '');
const editsQueueLacksFolder = (row) => row.field === 'folder' && row.state === 'pending' && !editsQueueMoveFolder(row);

// A folder row and a bonus disc move files when written: approved only where moving files is allowed.
const editsQueueMovesFiles = (row) => row.field === 'folder' || row.field === 'bonus_disc';
const editsQueueMayNotMove = (row) => editsQueueMovesFiles(row)
  && window.AlbumHavenCapabilities?.allows?.('library.files.move') !== true;
// A joined album's disc folder: its row names the album folder and the disc ("2002 - Album/CD2").
const editsQueueIsDiscFolder = (row) => row.kind === 'album_folder' && /.\/CD\d+$/.test(String(row.proposed_value || ''));

// An unread album in one file is approved alone, from its own dialog.
const editsQueueApprovable = (row) => row.section === 'review' && !editsQueueLacksFolder(row) && !editsQueueMayNotMove(row)
  && !(row.changes !== undefined && ['one_file_cue', 'one_file_split', 'files_convert'].includes(row.kind));

const editsQueueRestChanges = (rests) => rests.reduce((sum, rest) => sum + rest.changes, 0);

// Every change waiting for approval is listed and approved: Approve all shows solid, and clicking it clears the
// approvals.
function editsQueueAllApproved() {
  const flat = editsQueueFlatPage();
  if (flat) {
    const waiting = flat.rows.filter((row) => row.section === 'review' && !isOwnDialogRow(row));
    return !flat.outdated && flat.nextAfter === null && waiting.length > 0 && waiting.every((row) => row.state === 'approved');
  }
  const pages = (editsQueue.sections.review || []).map((group) => [group, editsQueue.pages[`review:${group.kind}`]]);
  if (!pages.every(([group, page]) => page && !page.outdated && page.nextAfter === null && page.rows.length === group.rows)) return false;
  // A row with a dialog of its own (a split, a conversion) is approved there, never by Approve all; nor is one
  // without a folder to move to.
  const approvable = pages.flatMap(([, page]) => page.rows)
    .filter((row) => !isOwnDialogRow(row) && !editsQueueLacksFolder(row));
  return approvable.length > 0 && approvable.every((row) => row.state === 'approved');
}

// Whether Approve all has a row to approve: a waiting kind other than one approved from its own dialog, or one whose
// every row lacks a folder to move to.
function editsQueueHasApprovable() {
  return (editsQueue.sections.review || []).some((group) => {
    const page = editsQueue.pages[`review:${group.kind}`];
    const read = page && !page.outdated && page.nextAfter === null && page.rows.length > 0;
    return !isOwnDialogRow(group) && !(read && page.rows.every(editsQueueLacksFolder));
  });
}

// An album held as one file: split into files, or (a file the app does not cut) given a CUE sheet.
const EDITS_QUEUE_ONE_FILE_KINDS = new Set(['one_file_split', 'one_file_cue']);
function isOneFileRow(row) {
  return EDITS_QUEUE_ONE_FILE_KINDS.has(row.kind);
}
// An album's files in a rare lossless format, converted file by file.
const EDITS_QUEUE_CONVERT_KIND = 'files_convert';
// A row (or a group, by its kind) decided in a dialog of its own: Split, or Convert.
function isOwnDialogRow(row) {
  return isOneFileRow(row) || row.kind === EDITS_QUEUE_CONVERT_KIND;
}

function buildEditsQueueApproveHtml(label, approved, attributes, { disabled = false } = {}) {
  return ButtonComponent.renderButton({ label, variant: approved ? 'primary' : 'tonal', size: 'small',
    disabled, attributes: { ...attributes, 'aria-pressed': String(approved) } });
}

// The one Approve / Undo pair: all of the page, or the selection with its count and a reset. Approve decides only
// changes waiting for approval.
function buildEditsQueueTopActionsHtml() {
  // A search acts on what it shows: the buttons for the whole queue stay in their places, switched off. With a filter
  // they decide all it shows, and say so.
  const searching = Boolean(editsQueue.query);
  const listed = (editsQueue.kinds || []).length > 0;
  if (!listed && !editsQueueNarrowed()) return '';
  const rests = editsQueueSelectedRests();
  // What is not read yet of a selected kind counts as its rows would: one waiting for approval, or one applied.
  const picked = [...editsQueueSelectedRows(), ...rests];
  const whole = (searching || !listed) && !picked.length;
  const scope = (rows) => (picked.length ? `selected (${rows.reduce((sum, row) => sum + (row.changes ?? 1), 0)})` : editsQueueFilterOn() ? 'all shown' : 'all');
  // Each button names the changes it decides: Approve those waiting for approval.
  const waiting = picked.length ? picked.filter(editsQueueApprovable) : null;
  const written = picked.filter((row) => row.undo_ref);
  const approvable = waiting ? waiting.length > 0 : editsQueueHasApprovable();
  const approved = waiting ? waiting.every((row) => row.state === 'approved') : editsQueueAllApproved();
  // A selection whose decision is on its way is not decided again.
  const off = whole || editsQueueBusy() || !canReviewMusicBrainzCorrections() || picked.some((row) => editsQueue.waiting.has(row.id));
  return `${
    approvable ? buildEditsQueueApproveHtml(`Approve ${scope(waiting)}`, approved, { 'data-edits-queue-top-action': 'approve' }, { disabled: off }) : ''}${
    ButtonComponent.renderButton({ label: `Undo ${scope(picked)}`, size: 'small', disabled: off,
      attributes: { 'data-edits-queue-top-action': 'undo' } })}${
    written.length ? ButtonComponent.renderButton({ label: `Undo write (${written.length})`, size: 'small',
      disabled: off || written.some((row) => editsQueueRowActionOff(row, 'undo-write')),
      attributes: { 'data-edits-queue-top-action': 'undo-write' } }) : ''}${
    // Applied, written and undone changes leave the queue; Undo and Log History keep them.
    ButtonComponent.renderButton({ label: 'Clear applied', size: 'small',
      disabled: editsQueueNarrowed() || editsQueueBusy() || !canReviewMusicBrainzCorrections() || !(editsQueue.sections.applied || []).length,
      attributes: { 'data-edits-queue-clear-applied': '1' } })}${
    picked.length ? ButtonComponent.renderActionButton({ ariaLabel: 'Clear selection', title: 'Clear selection', icon: 'close',
      size: 'small', presentation: 'bare', attributes: { 'data-edits-queue-clear-selection': '1' } }) : ''}`;
}

// Whether a row's button is off: while its own decision is on its way or the whole queue is being decided, and where it
// is not allowed. Undoing a written CUE sheet removes a file and redoing one writes it: only where files may be written.
// A row is being saved now; one standing for several is when any of them is.
function editsQueueRowSaving(row) {
  return row.saving === true || (row.members || []).some((member) => member.saving === true);
}

function editsQueueRowActionOff(row, action) {
  const writesFile = action === 'redo' ? row.kind === 'one_file_cue' : action !== 'approve' && row.state === 'written';
  return editsQueue.busy === 'queue' || Boolean(editsQueue.deciding) || (row.members || [row]).some((member) => editsQueue.waiting.has(member.id))
    || editsQueueRowSaving(row)
    || !canReviewMusicBrainzCorrections() || (action === 'approve' && editsQueueLacksFolder(row))
    || (writesFile && window.AlbumHavenCapabilities?.allows?.('library.files.edit_tags') !== true);
}

// The tags whose two values a row tells apart: what the app shows, and what the file holds.
const EDITS_QUEUE_TAGS = new Set(['album', 'edition', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total',
  'track_number', 'year', 'disc_subtitle']);
function editsQueueWhereText(row) {
  if (!EDITS_QUEUE_TAGS.has(row.field) || row.save_id || ['track_order', 'broken_file', 'loose_track'].includes(row.kind)) return '';
  const file = row.state === 'written' ? 'new' : row.to_write ? 'at the next write' : 'old';
  return `App: ${editsQueueAppShows(row) ? 'new' : 'old'} · File: ${file}`;
}

// Whether the app shows a row's new value: not of an undone change, and of a waiting one where the server says so, or
// where only its write was taken back (`held`).
const editsQueueAppShows = (row) => row.state !== 'undone' && (row.state !== 'pending' || Boolean(row.shown || row.held));

// A row's change once decided, as a fresh read of the queue gives it. An approved change of the automatic ones is applied
// again. Write to files writes what was approved, but for a change it never writes; one that a Redo made automatic
// again only where it writes those. After a Redo, or an approval that ends a taken back write's wait, the page does not
// know whether the app would show the change if it waited again (`shown_unknown`).
function editsQueueDecidedRow(row, action) {
  const state = action === 'redo' ? editsQueueRedoneState(row)
    : action === 'approve' ? (row.mode === 'auto' ? 'applied' : 'approved')
      : action === 'undo' ? 'undone' : 'pending';
  const stands = state === 'approved' || (state === 'applied' && (action === 'approve' || editsQueueWritesAutomatic()));
  return { ...row, state, section: state === 'applied' ? 'applied' : action === 'redo' ? 'review' : row.section,
    held: action === 'undo-write', to_write: stands && !row.shown_only,
    shown_unknown: action === 'redo' || Boolean(row.held) };
}

// The names a row shows its album and song by, by the field that changes them.
const EDITS_QUEUE_NAMED_BY = { title: 'track_title', album: 'album_title', album_artist: 'artist_name' };
const editsQueueNameKey = (row, field) => JSON.stringify([field, row.album_key,
  ...(field === 'title' ? [Number(row.disc_number || 0), Number(row.track_number || 0)] : [])]);

// Every loaded row names its album and song as the app shows them once the `decided` rows stand as they are now: the
// other changes of the same album or song too. The Flat view keeps an album where it stood (`placed_by`). A loose track
// goes by its tags until they are written.
function renameEditsQueueRows(decided) {
  const albums = new Set(decided.map((row) => row.album_key));
  const names = new Map(decided.filter((row) => EDITS_QUEUE_NAMED_BY[row.field] && row.kind !== 'loose_track' && !row.save_id
    && (row.field !== 'title' || row.track_number))
    .map((row) => [editsQueueNameKey(row, row.field), editsQueueAppShows(row) ? row.proposed_value : row.current_value]));
  if (!names.size) return;
  Object.values(editsQueue.pages).forEach((page) => {
    page.rows = page.rows.map((row) => {
      if (!albums.has(row.album_key)) return row;
      const changed = Object.entries(EDITS_QUEUE_NAMED_BY).map(([field, name]) => [name, names.get(editsQueueNameKey(row, field))])
        .filter(([name, now]) => now !== undefined && now !== row[name] && (name !== 'track_title' || row.track_number));
      return changed.length ? { ...row, placed_by: row.placed_by || [row.artist_name || '', row.album_title || ''],
        ...Object.fromEntries(changed) } : row;
    });
  });
}

// A row's buttons tell its state: a change waiting for approval shows its Approve (solid once approved), one applied
// automatically says so; both can be undone, and an undone one redone. A written tag has both ways back: Undo (the
// file and the app show the old value) and Undo write (the file alone; the change waits again). No word stands beside
// a button that tells the state.
function buildEditsQueueRowActionsHtml(row) {
  if (row.state === 'undone') {
    return `<span class="edits-queue-row-actions">${buildStatusBadgeHtml({ label: 'Undone', size: 'small' })}${
      ButtonComponent.renderButton({ label: 'Redo', size: 'small',
        disabled: editsQueueRowActionOff(row, 'redo'),
        attributes: { 'data-edits-queue-row-action': 'redo', 'data-edits-queue-row-id': row.id } })}</span>`;
  }
  // A finished split or conversion has no Undo: its old file has left the library.
  if (row.state === 'finished') {
    return `<span class="edits-queue-row-actions">${buildStatusBadgeHtml({ label: 'Applied', size: 'small' })}</span>`;
  }
  // An album in one file is decided from its Split dialog, only where its file change is allowed: a split moves
  // files, a CUE sheet writes one.
  // A conversion replaces files with new ones, as a split does.
  const converts = row.kind === EDITS_QUEUE_CONVERT_KIND;
  const oneFile = isOneFileRow(row);
  const needed = row.kind === 'one_file_split' || converts ? EDITS_QUEUE_MOVE_ACTION : 'library.files.edit_tags';
  const decide = editsQueueMayNotMove(row)
    || ((oneFile || converts) && window.AlbumHavenCapabilities?.allows?.(needed) !== true) ? ''
    : buildEditsQueueApproveHtml(converts ? 'Convert' : oneFile ? 'Split' : 'Approve', row.state === 'approved',
      { 'data-edits-queue-row-action': 'approve', 'data-edits-queue-row-id': row.id }, { disabled: editsQueueRowActionOff(row, 'approve') });
  const done = row.undo_ref ? ButtonComponent.renderButton({ label: 'Undo write', size: 'small',
    ariaLabel: 'Undo write: this change is written to its file',
    disabled: editsQueueRowActionOff(row, 'undo-write'),
    attributes: { 'data-edits-queue-row-action': 'undo-write', 'data-edits-queue-row-id': row.id } })
    : buildStatusBadgeHtml({ label: 'Applied', size: 'small' });
  return `<span class="edits-queue-row-actions">${row.section === 'review' ? decide : done}${ButtonComponent.renderButton({ label: 'Undo', size: 'small',
    disabled: editsQueueRowActionOff(row, 'undo'),
    attributes: { 'data-edits-queue-row-action': 'undo', 'data-edits-queue-row-id': row.id } })}</span>`;
}

// The release each row comes from, as its service's icon linking to it, with no service name.
function buildEditsQueueSourceHtml(row) {
  const links = [
    // A release found by sound links to itself, not to the one the album has.
    row.sound ? ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', variant: 'icon', subject: 'this release',
      href: `https://musicbrainz.org/release-group/${row.proposed_value}` })
      : row.release_mbid && ButtonComponent.renderExternalServiceLink({ service: 'musicbrainz', variant: 'icon', subject: 'this release',
        href: `https://musicbrainz.org/release/${row.release_mbid}` }),
    row.discogs_release_id && ButtonComponent.renderExternalServiceLink({ service: 'discogs', variant: 'icon', subject: 'this release',
      href: `https://www.discogs.com/release/${row.discogs_release_id}` }),
  ].filter(Boolean);
  return links.length ? `<span class="ui-external-link-list">${links.join('')}</span>` : '';
}

// What a row's tag holds now: an empty disc number and a loose track's empty tag read "none".
const editsQueueCurrentText = (row) => (((row.kind === 'loose_track' || row.field === 'edition') && !row.current_value)
  || (row.field === 'disc_number' && !Number(row.current_value || 0)) ? 'none' : row.current_value);

// An album's proposed order, every move shown at once. A song goes to another place (its track or disc number changes),
// named by its title with the place it leaves and the one it takes; or, where the files stay and their titles stand on
// each other's songs, a place takes the title of the song it holds.
const EDITS_QUEUE_ORDER_PLACES = Object.freeze({ track_number: 'Track', disc_number: 'Disc' });
const EDITS_QUEUE_ORDER_TEXTS = Object.freeze({
  places: (count) => (count === 1 ? '1 song changes place' : `${count} songs change places`),
  titles: (count) => (count === 1 ? '1 track takes another song\u2019s title' : `${count} tracks take each other\u2019s titles`),
});
function buildEditsQueueOrderHtml(row) {
  const moved = new Set(row.members.map((member) => `${member.disc_number}:${member.track_number}`)).size;
  const change = window.AlertComponent.buildAlertLabelChangeHtml;
  const moves = row.members.map((member) => {
    const place = EDITS_QUEUE_ORDER_PLACES[member.field];
    const at = (value) => (Number(value || 0) ? `${place} ${value}` : `No ${place.toLowerCase()}`);
    return `<li>${place
      ? `<span>${escapeHtml(member.track_title || `Track ${member.track_number}`)}</span>${change({ from: at(member.current_value), to: at(member.proposed_value) })}`
      : `<span>${escapeHtml(`Track ${member.track_number} ${editsQueueFieldLabel(member.field).toLowerCase()}`)}</span>${change({ from: editsQueueCurrentText(member), to: member.proposed_value })}`}</li>`;
  }).join('');
  const summary = EDITS_QUEUE_ORDER_TEXTS[row.members.some((member) => EDITS_QUEUE_ORDER_PLACES[member.field]) ? 'places' : 'titles'](moved);
  return `<div class="edits-queue-order"><div>${escapeHtml(summary)}</div><ul class="edits-queue-order__moves">${moves}</ul></div>`;
}

// Phones (Problematic Files' grouped tables): one cell holds the row's two lines, the actions beside it, and the
// column headers are for screen readers only.
// The change column is the one that gives way: its labels wrap, so the table fits a 1024 px window without scrolling.
const EDITS_QUEUE_TABLE = {
  columns: 'minmax(96px,13fr) minmax(120px,19fr) minmax(104px,14fr) minmax(84px,9fr) minmax(200px,42fr) 64px 150px',
  columnsConfig: [{ key: 'artist', label: 'Artist', visibility: 'desktop' }, { key: 'album', label: 'Album', visibility: 'desktop' },
    { key: 'track', label: 'Track', visibility: 'desktop' }, { key: 'field', label: 'Field', visibility: 'desktop' },
    { key: 'change', label: 'Change', visibility: 'desktop' }, { key: 'source', label: 'Source', visibility: 'desktop' },
    { key: 'summary', label: 'Change', visibility: 'mobile' },
    { key: 'actions', label: '', header: 'absent', action: true }],
  headers: 'visible', density: 'compact', overflow: 'local', mobile: 'grouped', mobileColumns: 'minmax(0,1fr) auto',
  mobileHeaders: 'hidden', frame: 'outline',
};

// A broken file that stayed after its approval says why beside its change, and keeps waiting.
// So does a folder whose files were not moved, and a loose track's tag that was not written.
// An album title the user typed and kept against the match says, while it waits, that only an approval applies it.
const EDITS_QUEUE_BY_HAND_TEXT = 'Renamed by hand: applied only when approved';
function withStayedReasonHtml(row, change) {
  const told = row.reason ? { severity: 'warning', message: row.reason }
    : row.by_hand ? { severity: 'info', message: EDITS_QUEUE_BY_HAND_TEXT } : null;
  return told ? `<span class="edits-queue-change edits-queue-change--reason"><span>${change}</span>${window.AlertComponent.buildSmallAlertHtml(told)}</span>` : change;
}

// An album in one file: its one file becomes the release's tracks (CUE sheet) or files (split).
// An album in one file whose last write failed says so after its change; it stays approved, the next Write to files
// tries it again, and the run's summary and Log History hold why.
function buildOneFileChangeHtml(row) {
  const count = Number(row.proposed_value);
  const failed = row.reason && row.state !== 'written' ? buildStatusBadgeHtml({ label: 'Couldn\'t write CUE', size: 'small' }) : '';
  const change = window.AlertComponent.buildAlertLabelChangeHtml({ from: 'One file',
    to: `${count} ${row.kind === 'one_file_split' ? 'files' : 'tracks'}` });
  return failed ? `<span class="edits-queue-change">${change}${failed}</span>` : change;
}

// The format a conversion makes, as its row and dialog name it: the library's "Convert rare lossless formats to".
function editsQueueConvertedFormat(format = editsQueue.settings?.rare_lossless_format) {
  return format === 'mp3' ? 'MP3' : 'FLAC';
}

// An album's files in a rare lossless format: how many become files in the library's chosen format.
function buildConvertChangeHtml(row) {
  const count = Number(row.proposed_value);
  return window.AlertComponent.buildAlertLabelChangeHtml({ from: `${count} ${count === 1 ? 'file' : 'files'}`,
    to: editsQueueConvertedFormat(row.made || undefined) });
}

// A found track's folder change: from the shared folder to a new one (its track column shows its release place).
// An album's files outside its folder: that folder alone, as the one they go to exists and its Move to line names it.
// A row that cannot be approved yet, for want of a folder, says so.
function buildFolderChangeHtml(row, from) {
  const change = row.kind === 'album_folder' ? `<span>${escapeHtml(from)}</span>`
    : window.AlertComponent.buildAlertLabelChangeHtml({ from, to: 'New folder' });
  return withStayedReasonHtml(row, editsQueueLacksFolder(row)
    ? `<span class="edits-queue-change">${change}${buildStatusBadgeHtml({ label: 'Choose a folder first', size: 'small' })}</span>`
    : change);
}

// Who may name the folder a found track moves to.
const EDITS_QUEUE_MOVE_ACTION = 'library.files.move';

// A folder row's "Move to" line, attached under it. A found track's: the folder to hold the album folder (proposed where
// the artist's other albums stand), and dim after it the album folder's name (the app's, or the user's own once
// changed). An album's files outside its folder: the whole path they move to, the album's own folder until the user
// names another. A folder that can't be used stays in the box with why.
function editsQueueMoveLine(row) {
  if (row.field !== 'folder' || window.AlbumHavenCapabilities?.allows?.(EDITS_QUEUE_MOVE_ACTION) !== true) return null;
  const named = editsQueueFolderAsked(row);
  const input = window.AlbumHavenPathInput.render({ value: row.move_typed ?? editsQueueMoveFolder(row), error: row.move_error || '',
    placeholder: named, ariaLabel: named, browseLabel: 'Choose folder',
    canBrowse: window.AlbumHavenCapabilities?.allows?.('library.filesystem.browse') === true,
    ...(editsQueueIsDiscFolder(row) ? { suffix: { text: `/${row.proposed_value}` } }
      : row.kind === 'album_folder' ? { showEnd: true } : { suffix: { text: `/${editsQueueAlbumFolderName(row)}`, editable: true } }) });
  return { key: `${row.id}:move`, attached: true, dataAttributes: { 'edits-queue-move': row.id },
    fullSpanContent: `<div class="edits-queue-move"><span class="edits-queue-move__label">Move to</span><span class="edits-queue-move__field">${input}</span></div>` };
}

const editsQueueFolderAsked = (row) => (row.kind === 'album_folder' && !editsQueueIsDiscFolder(row)
  ? 'Folder to move the files to' : 'Folder for the album');
const editsQueueAlbumFolderName = (row) => (row.move_folder_custom === true && row.move_folder) || row.folder_name || row.move_folder || '';

// What became of a finished split's or conversion's old file, attached under its row like the "Move to" line.
function editsQueueOldFileLine(row) {
  return row.old_file ? { key: `${row.id}:old`, attached: true, fullSpanContent: '<div class="edits-queue-move">'
    + `<span class="edits-queue-move__label">Old file</span><span>${escapeHtml(row.old_file)}</span></div>` } : null;
}

// A row, and under it a found track's "Move to" line or a finished change's "Old file" line.
function editsQueueTableRows(row) {
  const oldFile = editsQueueOldFileLine(row);
  if (oldFile) return [editsQueueTableRow(row), oldFile];
  const line = editsQueueMoveLine(row);
  return line ? [editsQueueTableRow(row, { moves: true }), line] : [editsQueueTableRow(row)];
}

// Save (or with an empty box clear) the folder a user named for a found track; '' once it is saved, else why not.
async function saveEditsQueueMoveTarget({ albumKey, trackId, parentPath, folderName, custom }) {
  try {
    const response = await fetch('/api/musicbrainz/corrections/move-target', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ album_key: albumKey, local_track_id: trackId, parent_path: String(parentPath || '').trim(),
        folder_name: folderName, folder_name_custom: custom === true }) });
    const body = await response.json().catch(() => ({}));
    if (response.ok) return '';
    return (typeof body?.detail === 'string' && body.detail) || 'MusicBrainz corrections are unavailable.';
  } catch (_error) {
    return 'MusicBrainz corrections are unavailable.';
  }
}

// What a "Move to" line shows stays on its stored rows (the shown row is built from them per render), drawn at once.
function keepEditsQueueMove(row, facts) {
  [row, ...(row.members || [])].forEach((target) => Object.assign(target, facts));
  renderEditsQueueKind(row.kind);
}

// The "Move to" lines rendered under ``root`` keep their dim album folder name after the typed text; taking it
// (a click) marks the line, so its next save reads the name from the box.
function bindEditsQueueMoveLines(root) {
  root?.querySelectorAll?.('[data-edits-queue-move]:not([data-edits-queue-move-bound])').forEach((line) => {
    line.setAttribute('data-edits-queue-move-bound', '1');
    const field = line.querySelector('.ui-path-input--suffixed');
    if (field) window.AlbumHavenPathInput.bindSuffix(field, { onAdopt: () => line.setAttribute('data-edits-queue-move-adopted', '1') });
  });
}

// "Choose folder" on a "Move to" line: the folder chosen fills the box and is saved.
async function chooseEditsQueueMoveFolder(button) {
  const input = button.closest('[data-edits-queue-move]')?.querySelector('input');
  const failed = (error) => { showToast(editsQueueFailureText(error, 'Unable to browse folders.'), 'error'); return null; };
  const chosen = input && await window.AlbumHavenPathInput.choose({ title: 'Choose folder', onError: failed }).catch(failed);
  if (!chosen || !input.isConnected) return;
  input.value = chosen;
  input.dispatchEvent(new Event('input'));
  await handleEditsQueueMoveChange({ target: input });
}

// A "Move to" box changed (on leaving it, or Enter): saved by its track. Until the user takes the dim album folder
// name (a click on it), the box holds the parent alone and the name stays the app's or the one saved; once taken, the
// box's last part is the name. What was saved stays on the row for the next render; the queue is drawn again where it
// changes what the row offers (its Approve, or an emptied box that is the album's own folder again).
async function handleEditsQueueMoveChange(event) {
  const line = event.target?.closest?.('[data-edits-queue-move]');
  const row = line && editsQueueShownListedRows().find((entry) => entry.id === line.getAttribute('data-edits-queue-move'));
  if (!row) return false;
  const text = String(event.target.value || '').trim();
  const lacked = editsQueueLacksFolder(row);
  let parentPath = text === row.move_home ? '' : text, folderName = editsQueueAlbumFolderName(row), custom = row.move_folder_custom === true;
  if (line.getAttribute('data-edits-queue-move-adopted') === '1' && text) {
    const cut = Math.max(text.lastIndexOf('/'), text.lastIndexOf('\\'));
    [parentPath, folderName, custom] = [text.slice(0, Math.max(cut, 0)), text.slice(cut + 1), true];
  }
  const target = { albumKey: row.album_key, trackId: row.local_track_id, folderName, custom };
  const saving = (async () => {
    const reason = await saveEditsQueueMoveTarget({ ...target, parentPath });
    // A refused folder stays in the box beside why, and the one before it is no longer the row's: nothing moves there.
    if (reason && row.move_parent) await saveEditsQueueMoveTarget({ ...target, parentPath: '' });
    keepEditsQueueMove(row, reason ? { move_parent: '', move_typed: text, move_error: reason }
      : { move_parent: parentPath, move_folder: folderName, move_folder_custom: custom, move_typed: undefined, move_error: '' });
    // The buttons over the list follow what may be approved.
    if (editsQueueLacksFolder(row) !== lacked) renderUtilityEditsQueue();
    return !reason;
  })();
  editsQueue.moveSaving = saving;
  return saving;
}

// Files move only into a folder that is named: the rows to approve without the ones that have none, whose boxes say so.
// A box left by the click on Approve is saved first.
async function editsQueueRowsWithFolders(rows) {
  if (!rows.some((row) => row.field === 'folder')) return rows;
  await editsQueue.moveSaving;
  const unnamed = rows.filter(editsQueueLacksFolder);
  unnamed.forEach((row) => keepEditsQueueMove(row, { move_error: row.move_error || `${editsQueueFolderAsked(row).replace('Folder', 'Name the folder')} first.` }));
  return rows.filter((row) => !unnamed.includes(row));
}

// A change's old and new value. A loose track's tag or an album's edition that holds nothing reads "none"; the edition
// changing with its album's title stands on a line of its own below it.
function buildEditsQueueValuesHtml(row) {
  const change = window.AlertComponent.buildAlertLabelChangeHtml;
  const values = change({ from: editsQueueCurrentText(row), to: row.proposed_value });
  if (!row.edition_change) return values;
  return `<span class="edits-queue-change">${values}</span><br><span class="edits-queue-change">`
    + `${change({ from: `Edition: ${row.edition_change.from || 'none'}`, to: row.edition_change.to })}</span>`;
}

function editsQueueTableRow(row, { moves = false } = {}) {
  const edit = row.kind === 'track_order' ? buildEditsQueueOrderHtml(row)
    : row.kind === 'broken_file' ? withStayedReasonHtml(row, escapeHtml('track will be deleted'))
      : row.kind === 'release_folder' ? buildFolderChangeHtml(row, 'In a shared folder')
        : row.kind === 'album_folder' ? buildFolderChangeHtml(row, row.move_from || row.current_value)
          : row.kind === 'one_file_cue' || row.kind === 'one_file_split' ? buildOneFileChangeHtml(row)
            : row.kind === EDITS_QUEUE_CONVERT_KIND ? buildConvertChangeHtml(row)
              : row.kind === 'sound_release' ? escapeHtml(row.sound?.title || '')
              : row.kind === 'loose_track' || row.by_hand ? withStayedReasonHtml(row, buildEditsQueueValuesHtml(row))
              : buildEditsQueueValuesHtml(row);
  // The user's own Edit Tags save says so after its change, and so does a change found by the songs' sound.
  const mark = row.save_id ? 'Manual edit' : row.sound ? soundLookupText('suggested', row.sound)
    : row.found_by === 'sound' ? soundLookupText('loose_track') : '';
  const change = mark ? `<span class="edits-queue-change">${edit}${buildStatusBadgeHtml({ label: mark, size: 'small' })}</span>`
    : edit;
  // Under the change; a phone has it after the field, or the state's word where the two do not apply.
  const where = escapeHtml(editsQueueWhereText(row));
  const changeCell = where ? `${change}<span class="edits-queue-where">${where}</span>` : change;
  const selected = editsQueue.selected.has(row.id);
  // A loose track has no number in an album: its title alone names it.
  const track = row.tracksLabel || (row.track_number ? [row.track_number, row.track_title].filter(Boolean).join(' · ')
    : row.kind === 'loose_track' ? row.track_title || '' : '');
  // A broken file's row names its track; its change says the rest.
  const field = row.kind === 'track_order' ? 'Track order' : row.kind === 'broken_file' ? ''
    : row.fieldLabel || editsQueueFieldLabel(row.field);
  const phoneField = [escapeHtml(field), where].filter(Boolean).join(' · ');
  const source = buildEditsQueueSourceHtml(row);
  return { key: row.id, dataAttributes: { 'edits-queue-row': row.id }, ariaSelected: selected,
    busyLabel: editsQueueRowSaving(row) ? 'Saving' : '',
    className: [selected ? 'album-track-table__row--selected' : '', row.state === 'undone' ? 'edits-queue-row--undone' : '',
      row.reason || row.by_hand ? 'edits-queue-row--reason' : ''].join(' '),
    cells: { artist: escapeHtml(row.artist_name || ''), album: escapeHtml(row.album_title || ''), track: escapeHtml(track),
      field: escapeHtml(field), change: changeCell, source,
      // A phone's one cell, two lines clear of the buttons beside it: what the row changes with its source at the
      // end, then its field and change. A row with a Move to line has its field after its album and its source
      // beside its change, so the Move to line hangs from the change.
      summary: moves
        ? `<div class="edits-queue-row-line">${escapeHtml([row.artist_name, row.album_title, track].filter(Boolean).join(' · '))}`
          + `${phoneField ? `<span class="edits-queue-row-field"> · ${phoneField}</span>` : ''}</div>`
          + `<div class="edits-queue-row-line edits-queue-row-change">${source}<span class="edits-queue-row-change__text">${change}</span></div>`
        : `<div class="edits-queue-row-line edits-queue-row-title"><span class="edits-queue-row-title__text">`
          + `${escapeHtml([row.artist_name, row.album_title, track].filter(Boolean).join(' · '))}</span>${source}</div>`
          + `<div class="edits-queue-row-line edits-queue-row-change--field">${phoneField ? `<span class="edits-queue-row-field">${phoneField}</span>` : ''}`
          + `<span class="edits-queue-row-change__text">${change}</span></div>`,
      actions: buildEditsQueueRowActionsHtml(row) } };
}

// Long lists mount only the rows near the screen (the shared virtualized list); without it every row is written.
const editsQueueVirtualList = () => window.ProblematicFilesVirtualList || null;
// The controls stay pinned over the top of the list: the rows come into view below them.
const editsQueueVisibleTop = () => getUtilityModalElements().detail?.querySelector?.('.edits-queue-controls')
  ?.getBoundingClientRect().bottom || 0;

function buildEditsQueueTableHtml(id, ariaLabel, rows) {
  return buildCompactDataTable({ ...EDITS_QUEUE_TABLE, id, ariaLabel,
    rows: editsQueueVirtualList() ? [] : rows.flatMap(editsQueueTableRows) });
}

// The height of a row in the kinds' lists: a sample's when the queue is drawn (sampleEditsQueueRow), then a listed one's
// (mountEditsQueueList).
let editsQueueRowStride = 0;
// What a kind's table takes beside its rows (its line of column names, which a phone's has not), and the width both
// were measured at: a kind listed at another width measures them anew.
let editsQueueTableRoom = 0;
let editsQueueMeasuredWidth = 0;

// The room a kind's first rows will take, from its counts: the loading line holds it, so the queue is as long before the
// rows arrive as after, and its scroll bar stays where it is.
function editsQueueKindRoom(group) {
  if (!editsQueueRowStride || !group) return 0;
  const read = (group.sections || []).reduce((sum, section) => {
    const held = (editsQueue.sections[section] || []).find(({ kind }) => kind === group.kind);
    const [albums, rows] = [Number(held?.albums) || 0, Number(held?.rows) || 0];
    if (!albums || !rows) return sum;
    // A page ends with the album that brings it to EDITS_QUEUE_PAGE_ROWS changes, or after EDITS_QUEUE_PAGE_SIZE albums.
    const each = rows / albums;
    return sum + Math.min(albums, EDITS_QUEUE_PAGE_SIZE, Math.ceil(EDITS_QUEUE_PAGE_ROWS / each)) * each;
  }, 0);
  return read ? Math.round(read * editsQueueRowStride + editsQueueTableRoom) : 0;
}

// Once the first row is measured: the kinds still waiting for their rows take their room. Under a held scroll bar
// that would move it, so it waits for the bar.
function holdEditsQueueUnreadRooms() {
  const api = editsQueueVirtualList();
  const tables = editsQueue.drawn?.tables;
  const hold = () => (editsQueue.kinds || []).forEach((group) => {
    const loading = getUtilityModalElements().detail
      ?.querySelector?.(`[data-edits-queue-kind-body="${cssEscape(group.kind)}"] > [data-edits-queue-kind-loading]`);
    const room = editsQueueKindRoom(group);
    if (loading?.style && room) loading.style.minHeight = `${room}px`;
  });
  if (api?.barHeld?.(tables)) api.afterBarReleased(hold);
  else hold();
}

// A kind's rows: its table, or while its first page is on its way (or it is collapsed and not yet read) a line.
function buildEditsQueueKindTableHtml(group) {
  const room = editsQueueKindRoom(group);
  const body = editsQueueKindPages(group).length ? buildEditsQueueTableHtml(`edits-queue-${group.kind}`,
    musicBrainzCorrectionKindName(group.kind), editsQueueOnlySelected(editsQueueShownRows(editsQueueKindRows(group))))
    : `<div class="utility-empty-state" data-edits-queue-kind-loading${editsQueueShowsUnreadable(group.kind) ? ' hidden' : ''}${
      room ? ` style="min-height: ${room}px"` : ''}>${EDITS_QUEUE_LOADING_TEXT}</div>`;
  return `<div data-edits-queue-kind-body="${escapeHtml(group.kind)}">${body}${buildEditsQueueUnreadableSlotHtml(group.kind)}</div>`;
}

// Under a kind's rows (in Flat, under the list): a page of them that could not be read, and Try again.
const editsQueueUnreadableKeys = (kind) => [...editsQueue.unreadable]
  .filter((key) => kind === 'flat' || EDITS_QUEUE_SECTIONS.some((section) => key === `${section}:${kind}`));

// Whether the kind says so now: not while another page of it is still being read. That read may fail as well, and
// Try again must then ask for all of them at once, never for a part that brings the button back.
const editsQueueShowsUnreadable = (kind) => {
  const unreadable = editsQueueUnreadableKeys(kind);
  const reading = [...editsQueue.pageReads.keys()]
    .some((key) => kind === 'flat' || EDITS_QUEUE_SECTIONS.some((section) => key === `${section}:${kind}`));
  return unreadable.length > 0 && !reading;
};

const buildEditsQueueUnreadableHtml = (kind) => (editsQueueShowsUnreadable(kind)
  ? `<div class="utility-empty-state compact" role="status"><span>These changes could not be loaded. ${ButtonComponent.renderButton({
    label: 'Try again', variant: 'tonal', size: 'small', attributes: { 'data-edits-queue-read-again': kind } })}</span></div>` : '');

const buildEditsQueueUnreadableSlotHtml = (kind) => `<div data-edits-queue-unreadable="${escapeHtml(kind)}">${buildEditsQueueUnreadableHtml(kind)}</div>`;

function setEditsQueueUnreadable(key, unreadable) {
  if (editsQueue.unreadable.has(key) === unreadable) return;
  if (unreadable) editsQueue.unreadable.add(key);
  else editsQueue.unreadable.delete(key);
  showEditsQueueUnreadable(key, true);
}

// The line of the kind `key` is a page of, as it stands now. A kind with no page that failed has none to draw or to
// take away, unless that just `changed`: the page is not searched for it.
function showEditsQueueUnreadable(key, changed = false) {
  if (state.utility.activeTab !== 'edits-queue') return;
  const kind = editsQueue.view === 'flat' ? 'flat' : key.slice(key.indexOf(':') + 1);
  if (!changed && !editsQueueUnreadableKeys(kind).length) return;
  const slot = getUtilityModalElements().detail?.querySelector?.(`[data-edits-queue-unreadable="${cssEscape(kind)}"]`);
  if (!slot || Boolean(slot.firstElementChild) === editsQueueShowsUnreadable(kind)) return;
  const change = () => {
    slot.innerHTML = buildEditsQueueUnreadableHtml(kind);
    const loading = slot.parentElement?.querySelector('[data-edits-queue-kind-loading]');
    if (loading) loading.hidden = editsQueueShowsUnreadable(kind);
  };
  const api = editsQueueVirtualList();
  if (api) api.keepPlaceBelow(slot, change, { visibleTop: editsQueueVisibleTop() });
  else change();
  moveEditsQueueLists();
}

// Try again on a kind (in Flat, on the list): the pages of it that failed, each once more.
function readEditsQueueUnreadable(kind) {
  return Promise.all(editsQueueUnreadableKeys(kind).map((key) => {
    if (key === EDITS_QUEUE_FLAT_PAGE) {
      const page = editsQueue.pages[key];
      if (page && !page.outdated) return loadEditsQueueFlatMore({ asked: true });
      editsQueue.filled.delete(key);
      return fillEditsQueueFlat({ asked: true });
    }
    const page = editsQueue.pages[key];
    const cut = key.indexOf(':');
    return loadEditsQueueKindPage(key.slice(0, cut), key.slice(cut + 1), { more: Boolean(page && !page.outdated), asked: true });
  }));
}

// Flat lists every change by album, then track, so a track's changes sit together (a title losing its
// "feat. …" beside the credit naming them), each still its own row.
const editsQueueFlatOrder = (row) => [...(row.placed_by || [row.artist_name || '', row.album_title || '']), row.album_key,
  Number(row.disc_number || 0), Number(row.members?.[0]?.track_number || row.track_number || 0), row.field];

function compareEditsQueueFlat(left, right) {
  const a = editsQueueFlatOrder(left), b = editsQueueFlatOrder(right);
  for (let index = 0; index < a.length; index += 1) {
    if (a[index] < b[index]) return -1;
    if (a[index] > b[index]) return 1;
  }
  return 0;
}

// The flat list's rows. Read by the stored order, an album stands where its page put it, never by the name it shows;
// the device's own unsaved changes, which no page holds, stand by their names before the first album after them.
function editsQueueFlatRows() {
  const rows = editsQueueOnlySelected(editsQueueShownListedRows()).sort(compareEditsQueueFlat);
  const flat = editsQueueFlatPage();
  if (!flat) return rows;
  const albums = new Map();
  flat.rows.forEach((row) => { if (!albums.has(row.album_key)) albums.set(row.album_key, { row, place: albums.size }); });
  const listed = [...albums.values()];
  const place = (row) => albums.get(row.album_key)?.place
    ?? (listed.find((album) => compareEditsQueueFlat(row, album.row) < 0)?.place ?? listed.length) - 0.5;
  const places = new Map(rows.map((row) => [row, place(row)]));
  return rows.sort((left, right) => places.get(left) - places.get(right));
}

// How many changes the flat list has: all of them once it reads its own pages, else the ones listed.
const editsQueueFlatCount = (rows) => (editsQueueFlatPage() && !editsQueue.onlySelected
  ? (editsQueue.kinds || []).reduce((sum, group) => sum + group.rows, 0) : rows.length);

const editsQueueChangeCount = (count) => `${count} change${count === 1 ? '' : 's'}`;

function buildEditsQueueFlatHtml() {
  const rows = editsQueueFlatRows();
  return `<div class="utility-detail-meta" data-edits-queue-flat-count>${editsQueueChangeCount(editsQueueFlatCount(rows))}</div>`
    + buildEditsQueueTableHtml('edits-queue-flat', 'Changes', rows) + buildEditsQueueUnreadableSlotHtml('flat');
}

// How many albums a filter's changes stand in is not known: an album stands in several states.
const editsQueueKindCount = (group) => `${group.albums === null ? '' : `${group.albums} ${group.kind === 'loose_track' ? 'track' : 'album'}${
  group.albums === 1 ? '' : 's'}, `}${editsQueueChangeCount(group.rows)}`;

const editsQueueKindSection = (group) => ({ title: musicBrainzCorrectionKindName(group.kind),
  count: editsQueueKindCount(group), open: editsQueueKindOpen(group.kind),
  bodyHtml: buildEditsQueueKindTableHtml(group), attributes: { 'data-edits-queue-kind-group': group.kind } });

function buildEditsQueueAutoSubmitHtml() {
  const settings = editsQueue.settings || {};
  const nextRun = settings.auto_submit_bulks ? formatEditsQueueTime(settings.next_run_at) : '';
  const title = settings.auto_submit_bulks ? `Runs every hour${nextRun ? `. Next run: ${nextRun}` : ''}.`
    : 'Off: files are written only when you click Write to files.';
  return `<span class="edits-queue-auto-submit" title="${escapeHtml(title)}">${buildGallerySwitchHtml({
    id: 'edits-queue-auto-submit', label: 'Auto submit bulks', inline: true, checked: settings.auto_submit_bulks === true,
    disabled: editsQueueBusy() || !canReviewMusicBrainzCorrections() })}</span>`;
}

const buildEditsQueueTopHtml = () => `<span class="edits-queue-top-actions" data-edits-queue-top>${buildEditsQueueTopActionsHtml()}</span>`;

// What the queue says about itself, between its controls and its changes.
const buildEditsQueueNoticesHtml = () => `${buildEditsQueueDecidingHtml() || buildEditsQueueRefreshingHtml()}${
  buildEditsQueueMeasuringHtml()}${buildEditsQueuePartialHtml()}`;

function buildEditsQueueCorrectionsHtml() {
  const groups = editsQueue.kinds || [];
  const flat = editsQueue.view === 'flat' && groups.length;
  const sections = flat ? [] : groups.map(editsQueueKindSection);
  const listed = `${flat ? buildEditsQueueFlatHtml() : ''}${sections.length ? buildAlbumTrackSectionsHtml(sections) : ''}`;
  // The phone page's three lines need the small switch; the same mark its styles go by.
  const phone = Boolean(getUtilityModalElements().overlay?.classList?.contains?.('is-mobile-page'));
  const empty = editsQueueNarrowed() ? 'No matching changes.' : 'Nothing is waiting for approval, and nothing was applied automatically.';
  return `<div class="utility-detected-actions utility-detected-actions--sticky edits-queue-controls">
      <span class="edits-queue-search" data-edits-queue-search></span>
      ${groups.length || editsQueueNarrowed() ? ButtonComponent.renderTextSwitch({ label: 'View', attribute: 'data-edits-queue-view', choice: true, onLabel: 'Grouped',
    offLabel: 'Flat', onValue: 'grouped', offValue: 'flat', on: editsQueue.view !== 'flat', ...(phone ? { size: 'small' } : {}) }) : ''}
      ${buildEditsQueueTopHtml()}
      <span class="edits-queue-output">${buildEditsQueueAutoSubmitHtml()}${
    buildEditsQueueWriteButtonHtml(canReviewMusicBrainzCorrections())}</span>
    </div>
    ${buildEditsQueueNoticesHtml()}
    ${listed ? `<div class="edits-queue-tables">${listed}</div>` : `<div class="utility-empty-state">${empty}</div>`}`;
}

// What a search says about itself: that it found more changes than it reads, so what is listed is only a part.
function buildEditsQueuePartialHtml() {
  const note = editsQueue.query && editsQueue.partial ? { title: 'Showing only the first matches', message: 'Type more to narrow the search.' } : null;
  return note ? `<div data-edits-queue-partial>${buildOnPageAlertHtml({ severity: 'info', role: 'status', flat: true,
    className: 'on-page-alert--compact', ...note })}</div>` : '';
}

// The search box is the shared search field (partials/search-input.html), taken once from the page's template and
// kept as one node: each render puts it back in the controls, so what is being typed and its caret stay.
const EDITS_QUEUE_SEARCH_PAUSE_MS = 250;
const EDITS_QUEUE_SEARCH_MAX_LENGTH = 200;
const EDITS_QUEUE_SEARCH_MAX_WORDS = 8;
// A search needs one word this long (the server's QUERY_WORD_MIN): its index answers nothing shorter, so shorter
// words alone would read every change. Beside a longer word they narrow what it found.
const EDITS_QUEUE_SEARCH_WORD_MIN = 3;

function editsQueueSearchBox() {
  if (editsQueue.searchBox) return editsQueue.searchBox;
  const box = document.getElementById?.('edits-queue-search-template')?.content?.firstElementChild?.cloneNode(true) || null;
  const input = box?.querySelector?.('input[type="search"]');
  if (!input) return null;
  input.maxLength = EDITS_QUEUE_SEARCH_MAX_LENGTH;
  // One read after a pause in typing; Enter and the search button read at once.
  input.addEventListener('input', () => {
    clearTimeout(editsQueue.searchTimer);
    editsQueue.searchTimer = setTimeout(() => searchEditsQueue(input.value), EDITS_QUEUE_SEARCH_PAUSE_MS);
  });
  const now = (event) => {
    event.preventDefault();
    clearTimeout(editsQueue.searchTimer);
    searchEditsQueue(input.value);
  };
  input.addEventListener('keydown', (event) => { if (event.key === 'Enter') now(event); });
  box.querySelector?.('[data-search-submit]')?.addEventListener('click', now);
  editsQueue.searchBox = box;
  return box;
}

function mountEditsQueueSearch(detail, typing) {
  const slot = detail.querySelector?.('[data-edits-queue-search]');
  const box = slot && editsQueueSearchBox();
  if (!box) return;
  const input = box.querySelector('input[type="search"]');
  if (!typing && input.value.trim().replace(/\s+/g, ' ') !== editsQueue.query) input.value = editsQueue.query;
  slot.append(box);
  if (typeof updateSearchClearAction === 'function') updateSearchClearAction(input);
  if (typing) {
    input.focus({ preventScroll: true });
    input.setSelectionRange(typing.start, typing.end);
  }
}

// The search's key of a name, as the server stores it (musicbrainz_corrections_search.py): case, Latin accents,
// punctuation and spacing ignored.
const editsQueueSearchKey = (value) => String(value ?? '').trim().toLowerCase().normalize('NFD')
  .replace(/([a-z])[\u0300-\u036f]+/g, '$1').normalize('NFC').replace(/[^\p{L}\p{N}]+/gu, '');

// Whether the typed search finds something by these names: every word in one of them. What this device alone holds
// (unsaved saves) is searched here; the stored changes are searched by the server.
function editsQueueSearchFinds(names) {
  const words = editsQueue.query.split(/\s+/).map(editsQueueSearchKey).filter(Boolean);
  if (!words.length) return true;
  const keys = names.map(editsQueueSearchKey).filter(Boolean);
  return words.every((word) => keys.some((key) => key.includes(word)));
}

function searchEditsQueue(value) {
  const words = String(value || '').slice(0, EDITS_QUEUE_SEARCH_MAX_LENGTH).split(/\s+/).filter((word) => editsQueueSearchKey(word))
    .slice(0, EDITS_QUEUE_SEARCH_MAX_WORDS);
  const short = words.length > 0 && !words.some((word) => editsQueueSearchKey(word).length >= EDITS_QUEUE_SEARCH_WORD_MIN);
  const query = short ? '' : words.join(' ');
  if (query === editsQueue.query) return null;
  editsQueue.query = query;
  return readEditsQueueNarrowed();
}

// The queue read for another search or filter.
function readEditsQueueNarrowed() {
  // Nothing acts on a row that is no longer shown.
  editsQueue.selected = new Set();
  editsQueue.onlySelected = false;
  editsQueue.searchCollapsed.clear();
  // The list before stays on screen until the read is drawn; nothing in it can be acted on meanwhile.
  getUtilityModalElements().detail?.querySelectorAll?.('.edits-queue-top-actions, .edits-queue-tables')
    .forEach((part) => part.setAttribute('inert', ''));
  if (editsQueue.loading) {
    editsQueue.outdated = true;
    return editsQueue.loading;
  }
  // One read of the found changes, drawn once when it arrives.
  return loadUtilityEditsQueue(true, { render: false });
}

// A refresh of every compared album (a new set of comparison rules) is checked off album by album as the
// background refresh drains it; the queue says how far it is while it runs.
function buildEditsQueueRefreshingHtml() {
  const run = editsQueue.refreshing;
  const total = Number(run?.total || 0);
  if (!total) return '';
  const checked = Math.min(total, Number(run.checked || 0));
  const label = `${checked.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} albums`;
  return `<div data-edits-queue-refreshing>${buildOnPageAlertHtml({ severity: 'info', role: 'status', flat: true,
    className: 'on-page-alert--compact', title: 'Updating suggestions', progress: { label, value: (checked / total) * 100 } })}</div>`;
}

// Approve all and Undo all are decided in the background: the queue says how far that is, and its buttons wait for the
// end.
const EDITS_QUEUE_RUN_TITLES = { approve: 'Approving changes', unapprove: 'Clearing approvals', undo: 'Undoing changes' };
const EDITS_QUEUE_RUN_POLL_MS = 1000;
let editsQueueRunTimer = null;

const editsQueueBusy = () => Boolean(editsQueue.busy || editsQueue.deciding);

function buildEditsQueueDecidingHtml() {
  const run = editsQueue.deciding;
  if (!run) return '';
  const total = Math.max(1, Number(run.total || 0));
  const checked = Math.min(total, Number(run.checked || 0));
  return `<div data-edits-queue-deciding>${buildOnPageAlertHtml({ severity: 'info', role: 'status', flat: true,
    className: 'on-page-alert--compact', title: EDITS_QUEUE_RUN_TITLES[run.action],
    progress: { label: `${checked.toLocaleString('en-US')} out of ${total.toLocaleString('en-US')}`, value: (checked / total) * 100,
      labelAtEnd: true } })}</div>`;
}

// The run as the server last said it; while it goes the page asks again.
function setEditsQueueDeciding(run) {
  editsQueue.deciding = run?.running ? run : null;
  if (editsQueue.deciding && !editsQueueRunTimer) editsQueueRunTimer = setTimeout(pollEditsQueueRun, EDITS_QUEUE_RUN_POLL_MS);
}

async function pollEditsQueueRun() {
  editsQueueRunTimer = null;
  if (!editsQueue.deciding) return;
  let run = editsQueue.deciding;
  try {
    const response = await fetch('/api/musicbrainz/corrections/rows/run', { headers: { Accept: 'application/json' } });
    if (response.ok) run = (await response.json()).run;
  } catch { /* Asked again below. */ }
  setEditsQueueDeciding(run);
  if (editsQueue.deciding) {
    // Only the progress repaints; the listed rows stay as they are.
    const place = getUtilityModalElements().detail?.querySelector?.('[data-edits-queue-deciding]');
    if (place && state.utility.activeTab === 'edits-queue') place.outerHTML = buildEditsQueueDecidingHtml();
    return;
  }
  if (run?.failed) showToast('The change could not be saved.', 'error', 3200);
  if (state.utility.activeTab === 'edits-queue') await loadUtilityEditsQueue(true);
  else editsQueue.outdated = true;
}

// One-file albums' files are measured in the background to find the gaps between their songs; the queue says how
// far that is while it runs.
function buildEditsQueueMeasuringHtml() {
  const run = editsQueue.measuring;
  const total = Number(run?.total || 0);
  if (!total) return '';
  const checked = Math.min(total, Number(run.checked || 0));
  const label = `${checked.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} files`;
  return `<div data-edits-queue-measuring>${buildOnPageAlertHtml({ severity: 'info', role: 'status', flat: true,
    className: 'on-page-alert--compact', title: 'Finding the gaps between songs\u2026',
    progress: { label, value: (checked / total) * 100 } })}</div>`;
}

function buildEditsQueueHtml() {
  let body;
  if (editsQueue.failed) {
    body = buildOnPageAlertHtml({ severity: 'error', title: 'Edits Queue unavailable', message: 'Unable to load the Edits Queue. Try again shortly.' });
    // The device's unsaved Edit Tags saves need no corrections read: they still show.
    if (editsQueue.kinds?.length || editsQueueNarrowed()) body += buildEditsQueueCorrectionsHtml();
  } else if (!editsQueue.kinds) {
    body = `<div class="utility-empty-state">${EDITS_QUEUE_LOADING_TEXT}</div>`;
  } else {
    body = buildEditsQueueCorrectionsHtml();
  }
  return `<div class="edits-queue"><div class="edits-queue-body">${body}</div></div>`;
}

// The kinds' lists stand below one another: one that opens, closes, gains or loses rows moves the others.
function moveEditsQueueLists(changed = null) {
  editsQueue.lists.forEach((list) => { if (list !== changed) list.moved(); });
}

function disposeEditsQueueLists() {
  editsQueue.lists.forEach((list) => list.dispose());
  editsQueue.lists.clear();
}

// What a drawn queue was drawn for: with another view, search or right it is drawn anew.
const editsQueueDrawnFor = () => JSON.stringify([editsQueue.view, editsQueueAskedWith(), canReviewMusicBrainzCorrections(),
  ...['library.files.edit_tags', EDITS_QUEUE_MOVE_ACTION, 'library.filesystem.browse'].map((action) => (
    window.AlbumHavenCapabilities?.allows?.(action) === true)),
  Boolean(getUtilityModalElements().overlay?.classList?.contains?.('is-mobile-page'))]);

// The queue's changes on the page, while they can take in what changed; else null.
function editsQueueDrawnTables() {
  const { drawn } = editsQueue;
  return drawn?.tables.isConnected && !editsQueue.failed && (editsQueue.kinds || []).length && editsQueueVirtualList()
    && (editsQueue.view !== 'flat' || editsQueue.lists.has('flat')) && drawn.key === editsQueueDrawnFor() ? drawn.tables : null;
}

function editsQueueElement(html) {
  const template = document.createElement('template');
  template.innerHTML = html.trim();
  return template.content.firstElementChild;
}

// The controls and the mounted rows' buttons as they are now: what did not change keeps its node.
// True when a control above the lists was replaced.
function updateEditsQueueControls(tables) {
  const detail = getUtilityModalElements().detail;
  let replaced = false;
  [['[data-edits-queue-top]', buildEditsQueueTopHtml()], ['.edits-queue-auto-submit', buildEditsQueueAutoSubmitHtml()],
    ['[data-edits-queue-write-slot]', buildEditsQueueWriteButtonHtml(canReviewMusicBrainzCorrections())]].forEach(([selector, html]) => {
    const node = detail.querySelector(selector);
    const next = editsQueueElement(html);
    if (!node || node.isEqualNode(next)) return;
    node.replaceWith(next);
    replaced = true;
  });
  const rows = new Map(editsQueueShownListedRows().map((row) => [row.id, row]));
  tables.querySelectorAll('[data-edits-queue-row-action]').forEach((button) => {
    const row = rows.get(button.getAttribute('data-edits-queue-row-id'));
    const off = row ? editsQueueRowActionOff(row, button.getAttribute('data-edits-queue-row-action')) : button.disabled;
    if (button.disabled !== off) ButtonComponent.setDisabled(button, off);
  });
  return replaced;
}

// True when the notices changed.
function updateEditsQueueNotices(tables) {
  const template = document.createElement('template');
  template.innerHTML = buildEditsQueueNoticesHtml();
  const next = [...template.content.children];
  const shown = [];
  for (let node = tables.previousElementSibling; node && !node.matches('.edits-queue-controls'); node = node.previousElementSibling) shown.unshift(node);
  if (shown.length === next.length && shown.every((node, index) => node.isEqualNode(next[index]))) return false;
  shown.forEach((node) => node.remove());
  tables.before(...next);
  return true;
}

// The kinds as they are now: each keeps its section and its rows; one gained or lost comes or goes alone.
function updateEditsQueueKinds(tables) {
  const frame = tables.querySelector('.album-track-table__frame');
  const sections = new Map([...tables.querySelectorAll('[data-edits-queue-kind-group]')]
    .map((section) => [section.getAttribute('data-edits-queue-kind-group'), section]));
  sections.forEach((section, kind) => {
    if (editsQueueGroup(kind)) return;
    editsQueue.lists.get(kind)?.dispose();
    editsQueue.lists.delete(kind);
    section.remove();
  });
  let before = null;
  // The counts are written once every list is drawn: a text written between two lists has the next one lay the page
  // out again before it can read its place.
  const counts = [];
  editsQueue.kinds.forEach((group) => {
    const { kind } = group;
    let section = sections.get(kind);
    const isNew = !section;
    if (isNew) {
      section = editsQueueElement(buildAlbumTrackSectionsHtml([editsQueueKindSection(group)]))
        .querySelector('[data-edits-queue-kind-group]');
    }
    const place = before ? before.nextElementSibling : frame.firstElementChild;
    if (place !== section) frame.insertBefore(section, place);
    before = section;
    if (isNew) {
      if (typeof syncAlbumTrackTableSections === 'function') syncAlbumTrackTableSections({ querySelectorAll: () => [section] });
      mountEditsQueueList(kind);
      return;
    }
    const count = section.querySelector('.album-track-table__disc-count');
    if (count && count.textContent !== editsQueueKindCount(group)) counts.push([count, editsQueueKindCount(group)]);
    const open = editsQueueKindOpen(kind);
    if (section.open !== open) section.open = open;
    if (open && editsQueueKindPages(group).length) {
      if (!editsQueueKindDrawnAsIs(kind, group)) renderEditsQueueKind(kind);
      return;
    }
    // Closed, or with no page here now: its rows are read when they are wanted.
    editsQueue.lists.get(kind)?.dispose();
    editsQueue.lists.delete(kind);
    const slot = section.querySelector('[data-edits-queue-kind-body]');
    const next = editsQueueElement(buildEditsQueueKindTableHtml(group));
    if (!slot.isEqualNode(next)) slot.replaceWith(next);
  });
  counts.forEach(([count, text]) => { count.textContent = text; });
}

// The loaded rows each kind's list was last given, by the list. A row that did not change is the same row (see
// changeEditsQueueRows), so a change to one kind draws the other kinds' lists no more.
const editsQueueKindGiven = new WeakMap();
// Of the selected changes alone a list shows a part of its rows, by a selection that changes in place: then, and
// the next time after it, the list is drawn.
function noteEditsQueueKindGiven(list, kind) {
  if (editsQueue.onlySelected) editsQueueKindGiven.delete(list);
  else editsQueueKindGiven.set(list, editsQueueKindRows(editsQueueGroup(kind) || {}));
}
function editsQueueKindDrawnAsIs(kind, group) {
  if (editsQueue.onlySelected) return false;
  const list = editsQueue.lists.get(kind);
  const given = list && editsQueueKindGiven.get(list);
  const rows = editsQueueKindRows(group);
  return Boolean(given) && given.length === rows.length && given.every((row, at) => row === rows[at]);
}

// Which kinds and rows are listed: while this stays the same, new counts change no list.
const editsQueueListedShape = () => JSON.stringify([
  (editsQueue.kinds || []).map((group) => [group.kind, group.sections]),
  Object.entries(editsQueue.pages).map(([key, page]) => [key, page.nextAfter ?? null,
    key.startsWith(`${EDITS_QUEUE_DEVICE}:`) ? page.rows : page.rows.map((row) => row.id)]),
  editsQueue.flatReady, editsQueue.statesReady, (editsQueue.choices || []).length]);

// New counts for the same kinds and rows: the count texts, the notices and the controls alone. No list is drawn
// again; they are only told to look at their place when something above them changed its height.
function updateEditsQueueCounts(tables) {
  let moved = false;
  if (editsQueue.view === 'flat') {
    const count = getUtilityModalElements().detail?.querySelector?.('[data-edits-queue-flat-count]');
    const text = editsQueueChangeCount(editsQueueFlatCount(editsQueueListRows('flat')));
    if (count && count.textContent !== text) count.textContent = text;
  } else {
    editsQueue.kinds.forEach((group) => {
      const section = tables.querySelector(`[data-edits-queue-kind-group="${cssEscape(group.kind)}"]`);
      const count = section?.querySelector('.album-track-table__disc-count');
      if (count && count.textContent !== editsQueueKindCount(group)) count.textContent = editsQueueKindCount(group);
      if (!section || (editsQueueKindOpen(group.kind) && editsQueueKindPages(group).length)) return;
      // Not listed: the room kept for its rows follows their number.
      const slot = section.querySelector('[data-edits-queue-kind-body]');
      const next = editsQueueElement(buildEditsQueueKindTableHtml(group));
      if (!slot || slot.isEqualNode(next)) return;
      slot.replaceWith(next);
      moved = true;
    });
  }
  moved = updateEditsQueueNotices(tables) || moved;
  moved = updateEditsQueueControls(tables) || moved;
  if (moved) moveEditsQueueLists();
}

// The selection keeps what is still listed.
function pruneEditsQueueSelection() {
  const { selection } = editsQueue;
  if (!selection) return;
  const listed = new Set([...editsQueueShownListedRows().map((row) => row.id), ...editsQueueSelectedRests().map((rest) => rest.key)]);
  const kept = [...editsQueue.selected].filter((id) => listed.has(id));
  const shown = selection.getSelectedPaths();
  editsQueue.selected = new Set(kept);
  if (kept.length !== shown.length || shown.some((id) => !editsQueue.selected.has(id))) selection.sync(kept);
}

function updateEditsQueueAfterRelease() {
  editsQueue.updateWaits = false;
  if (state.utility.activeTab === 'edits-queue') renderUtilityEditsQueue();
}

// The kinds drawn again: the first row on screen that is still listed stays where it is, also when a kind above it left.
function updateEditsQueueKindsInPlace(tables) {
  const rows = () => new Map([...tables.querySelectorAll('[data-edits-queue-row]')]
    .map((row) => [row.getAttribute('data-edits-queue-row'), row]));
  editsQueueVirtualList().keepRowsPlace(tables, () => updateEditsQueueKinds(tables), { rows, visibleTop: editsQueueVisibleTop(),
    mount: (id) => {
      const list = editsQueue.lists.get(editsQueueListedRows().find((row) => row.id === id)?.kind);
      list?.reveal(id);
      return Boolean(list);
    } });
}

// The drawn queue takes in what changed: a row that did not change keeps its node, its buttons and its place. False
// when there is no drawn queue to update.
function updateEditsQueueInPlace() {
  const tables = editsQueueDrawnTables();
  if (!tables) return false;
  // While the scroll bar is held nothing on the page moves: what changed shows once it is let go.
  if (editsQueueVirtualList().barHeld?.(tables)) {
    if (!editsQueue.updateWaits) editsQueueVirtualList().afterBarReleased(updateEditsQueueAfterRelease);
    editsQueue.updateWaits = true;
    return true;
  }
  const flat = editsQueue.view === 'flat';
  const place = flat ? editsQueueFlatPlace() : null;
  pruneEditsQueueSelection();
  updateEditsQueueNotices(tables);
  if (flat) renderEditsQueueKind('flat');
  else updateEditsQueueKindsInPlace(tables);
  tables.querySelectorAll('[data-edits-queue-unreadable]').forEach((slot) => {
    if (slot.firstElementChild && !editsQueueUnreadableKeys(slot.getAttribute('data-edits-queue-unreadable')).length) slot.replaceChildren();
  });
  updateEditsQueueControls(tables);
  moveEditsQueueLists();
  if (flat) keepEditsQueueFlatPlace(place);
  watchEditsQueueUnreadKinds(tables);
  return true;
}

// Another Settings tab takes the page: the drawn queue is kept as it stands, with the place it was read at.
function leaveEditsQueueTab() {
  const { drawn } = editsQueue;
  if (!drawn?.tables.isConnected) return;
  drawn.host = editsQueueScroller(drawn.tables);
  drawn.top = drawn.host?.scrollTop || 0;
}

// Back from another Settings tab: the queue drawn before goes back on the page, so no row is built again. False when
// there is none to put back, or when it was drawn for another view, search or right.
function putEditsQueueBack(detail) {
  const { drawn } = editsQueue;
  if (!detail || !drawn?.root || drawn.tables.isConnected || !drawn.root.contains(drawn.tables) || editsQueue.failed
    || !(editsQueue.kinds || []).length || drawn.key !== editsQueueDrawnFor()) return false;
  const els = getUtilityModalElements();
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Edits Queue';
  if (els.list) els.list.innerHTML = '';
  detail.replaceChildren(drawn.root);
  if (drawn.host?.isConnected) drawn.host.scrollTop = drawn.top || 0;
  return true;
}

function renderUtilityEditsQueue() {
  const els = getUtilityModalElements();
  if (!els.overlay || !els.detail) return;
  settleEditsQueueOnlySelected();
  putEditsQueueBack(els.detail);
  if (updateEditsQueueInPlace()) return;
  editsQueue.drawn = null;
  if (els.sidebarLabel) els.sidebarLabel.textContent = 'Edits Queue';
  if (els.list) els.list.innerHTML = '';
  editsQueue.selection?.destroy();
  editsQueue.selection = null;
  const place = editsQueue.lists.has('flat') ? editsQueueFlatPlace() : null;
  disposeEditsQueueLists();
  const typed = editsQueue.searchBox?.querySelector('input[type="search"]');
  const typing = typed && document.activeElement === typed ? { start: typed.selectionStart, end: typed.selectionEnd } : null;
  const showFilter = holdEditsQueueFilter();
  els.detail.innerHTML = buildEditsQueueHtml();
  mountEditsQueueSearch(els.detail, typing);
  showFilter();
  const tables = els.detail.querySelector?.('.edits-queue-tables');
  if (!tables) return;
  if (tables.isConnected) editsQueue.drawn = { tables, root: els.detail.firstElementChild, key: editsQueueDrawnFor() };
  installEditsQueueSelection(tables);
  if (typeof syncAlbumTrackTableSections === 'function') syncAlbumTrackTableSections(tables);
  // Caught on its way down, as a toggle does not bubble: also of a kind that joins the drawn queue later.
  tables.addEventListener?.('toggle', ({ target: section }) => {
    const kind = section.getAttribute('data-edits-queue-kind-group');
    if (kind) toggleEditsQueueKind(kind, section.open);
  }, true);
  // Closing a kind never moves its heading, also at the page's end.
  tables.addEventListener?.('click', (event) => {
    const heading = event.target.closest?.('[data-edits-queue-kind-group] > summary');
    if (heading?.parentElement.open) editsQueueVirtualList()?.keepRoomBelow(tables);
    // The kinds below it come up with the click, before the toggle event.
    if (heading) moveEditsQueueLists();
  });
  // A "Move to" box is saved when it changes (leaving it, or Enter).
  tables.addEventListener?.('change', (event) => { void handleEditsQueueMoveChange(event); });
  bindEditsQueueMoveLines(tables);
  if (editsQueue.view === 'flat') {
    mountEditsQueueList('flat');
    keepEditsQueueFlatPlace(place);
  }
  else {
    mountEditsQueueLists((editsQueue.kinds || []).map((group) => group.kind));
    sampleEditsQueueRow(tables);
  }
  watchEditsQueueUnreadKinds(tables);
  flashEditsQueueFoundRow();
}

// The open kinds whose first page is not here yet, or outdated, and was not asked for since the queue was read.
const editsQueueUnreadKinds = () => (editsQueue.kinds || []).filter((group) => editsQueueKindOpen(group.kind)
  && !editsQueue.filled.has(group.kind)
  && (!editsQueueKindPages(group).length || editsQueueKindPages(group).some((page) => page.outdated)));

// The queue opens with the kinds of its first screen. Every other open kind then fills in by itself: one read at a
// time, in the order shown, a kind whose place is in view first. A read is one section's first page of one kind
// (EDITS_QUEUE_PAGE_SIZE albums at most), so the whole chain grows with the number of kinds, never with the
// queue. A collapsed kind is not read; the chain ends when the Edits Queue is left or a search starts.
function watchEditsQueueUnreadKinds(tables) {
  editsQueue.unread?.disconnect();
  editsQueue.unread = null;
  if (editsQueueReadsFlat()) {
    void fillEditsQueueFlat();
    return;
  }
  const unread = editsQueueUnreadKinds();
  if (!unread.length) return;
  if (editsQueue.view !== 'flat' && typeof IntersectionObserver === 'function') {
    editsQueue.unread = new IntersectionObserver((entries) => entries.forEach((entry) => {
      const kind = entry.target.getAttribute('data-edits-queue-kind-body');
      if (entry.isIntersecting) editsQueue.inView.add(kind);
      else editsQueue.inView.delete(kind);
    }));
    unread.forEach((group) => {
      const body = tables.querySelector?.(`[data-edits-queue-kind-body="${cssEscape(group.kind)}"]`);
      if (body) editsQueue.unread.observe(body);
    });
  }
  void fillEditsQueueUnreadKinds();
}

async function fillEditsQueueUnreadKinds() {
  if (editsQueue.filling) return;
  editsQueue.filling = true;
  try {
    for (;;) {
      // A search lists what it found, whole: nothing more is read for it, and it ends the chain.
      if (state.utility.activeTab !== 'edits-queue' || editsQueue.query || editsQueueReadsFlat()) return;
      const unread = editsQueueUnreadKinds();
      const group = unread.find((candidate) => editsQueue.inView.has(candidate.kind)) || unread[0];
      if (!group) return;
      // Asked once per read of the queue: a kind whose read failed is not asked again in a loop.
      editsQueue.filled.add(group.kind);
      for (const section of group.sections || []) {
        // A read from before the queue was read again ends first; its rows may be dropped.
        await editsQueue.pageReads.get(`${section}:${group.kind}`);
        await loadEditsQueueKindPage(section, group.kind);
      }
      // Left before it was read: the queue shown again asks for it.
      if (state.utility.activeTab !== 'edits-queue') editsQueue.filled.delete(group.kind);
    }
  } finally {
    editsQueue.filling = false;
  }
}

// A collapsed kind's rows are measured and mounted when it opens.
// During a search or a filter every kind with a match is open, whatever was closed before; one closed meanwhile stays
// closed for that one only.
const editsQueueClosedKinds = () => (editsQueueNarrowed() ? editsQueue.searchCollapsed : editsQueue.collapsed);
const editsQueueKindOpen = (kind) => !editsQueueClosedKinds().has(kind);
const editsQueueGroup = (kind) => (editsQueue.kinds || []).find((group) => group.kind === kind) || null;

// A kind's next pages, in each section with more.
function loadEditsQueueKindMore(kind, { ahead = false } = {}) {
  return Promise.all((editsQueueGroup(kind)?.sections || []).map((section) => loadEditsQueueKindPage(section, kind, { more: true, ahead })));
}

// The height of `html`, an item, listed in `body`: measured after another one, as every row but a list's first is: a row
// after a row has a rule above it. `height` lays the page out: read once everything to be measured is written.
function measureEditsQueueItem(body, html) {
  const before = body.children?.length || 0;
  body.insertAdjacentHTML('beforeend', html + html);
  const probes = [...(body.children || [])].slice(before);
  const height = () => probes.slice(probes.length / 2).reduce((sum, node) => sum + node.getBoundingClientRect().height, 0);
  return { height, remove: () => probes.forEach((node) => node.remove()) };
}

// Before any row is here: the kinds that wait keep the room of their rows from the first moment, also under a scroll
// bar taken by then. The first listed row measures anew.
function sampleEditsQueueRow(tables) {
  const loading = [...(tables.querySelectorAll?.('[data-edits-queue-kind-loading]') || [])]
    .find((node) => node.getBoundingClientRect?.().width);
  if (!loading || Math.abs(loading.parentElement.getBoundingClientRect().width - editsQueueMeasuredWidth) < 1) return;
  const id = 'edits-queue-sample';
  const table = editsQueueElement(buildEditsQueueTableHtml(id, '', []));
  loading.before(table);
  const body = table.querySelector('.compact-data-table-body');
  const row = { id, section: 'applied', state: 'applied', kind: 'case', field: 'title', artist_name: 'a', album_title: 'a',
    track_number: 1, track_title: 'a', current_value: 'a', proposed_value: 'A', members: [] };
  const item = measureEditsQueueItem(body, buildCompactDataTableRowsHtml({ ...EDITS_QUEUE_TABLE, id, rows: editsQueueTableRows(row) }));
  editsQueueRowStride = item.height();
  editsQueueTableRoom = table.getBoundingClientRect().height - body.getBoundingClientRect().height;
  table.remove();
  holdEditsQueueUnreadRooms();
}

// A kind's (or the flat view's) rows in the shared virtualized list: its rows near the screen are mounted, and
// the end of its rows near the screen reads its next page (the flat view: every kind's with more).
const mountEditsQueueList = (key) => mountEditsQueueLists([key]);

// Several lists at once: every kind's sample is written, then all are read, then all leave, and the lists are drawn
// together, so the page is laid out a few times in all and not a few times for each kind.
function mountEditsQueueLists(keys) {
  const samples = keys.map(sampleEditsQueueList).filter(Boolean);
  let measured = false;
  samples.forEach((sample) => {
    // While Settings is closed nothing can be measured: a kind that joins then takes the height measured last.
    const height = sample.item.height();
    sample.rowStride = height || editsQueueRowStride || undefined;
    const shown = sample.table.getBoundingClientRect();
    if (sample.key === 'flat' || !height || Math.abs(shown.width - editsQueueMeasuredWidth) < 1) return;
    editsQueueMeasuredWidth = shown.width;
    editsQueueTableRoom = shown.height - sample.body.getBoundingClientRect().height;
    editsQueueRowStride = sample.rowStride;
    measured = true;
  });
  samples.forEach((sample) => sample.item.remove());
  if (measured) holdEditsQueueUnreadRooms();
  const draws = samples.map((sample) => ({ list: createEditsQueueList(sample), items: sample.items }));
  samples.forEach((sample, at) => { if (sample.key !== 'flat') noteEditsQueueKindGiven(draws[at].list, sample.key); });
  if (draws.length > 1) editsQueueVirtualList().renderTogether(draws);
  else draws.forEach(({ list, items }) => list.render(items, ''));
}

// A list to be mounted, with its first item written into it to be measured. Null when it has no place or no rows here.
function sampleEditsQueueList(key) {
  const api = editsQueueVirtualList();
  const group = key === 'flat' ? null : editsQueueGroup(key);
  const table = getUtilityModalElements().detail?.querySelector?.(`#edits-queue-${key}`);
  const body = table?.querySelector?.('.compact-data-table-body');
  if (!api || !body || editsQueue.lists.has(key)
    || (key !== 'flat' && (!group || !editsQueueKindPages(group).length || !editsQueueKindOpen(key)))) return null;
  const tableId = table.id;
  const items = editsQueueListRows(key);
  // A row and its "Move to" line are one item of the list.
  const renderRow = (row) => buildCompactDataTableRowsHtml({ ...EDITS_QUEUE_TABLE, id: tableId, rows: editsQueueTableRows(row) });
  // The list's stride is an item's height in this layout, so its spacers hold the unmounted rows' place.
  return { key, table, body, items, renderRow, item: measureEditsQueueItem(body, items.length ? renderRow(items[0]) : '') };
}

function createEditsQueueList({ key, body, renderRow, rowStride }) {
  const api = editsQueueVirtualList();
  const list = api.create({
    list: body,
    rowStride,
    renderRow,
    visibleTop: editsQueueVisibleTop,
    // Its buttons and its selection change in place.
    rowVersion: (row) => JSON.stringify(row),
    // The selection goes over every kind's mounted rows: only when this list's changed, not for each list in every
    // frame of a scroll.
    onRowsChanged: () => { editsQueue.selection?.refreshRows(); bindEditsQueueMoveLines(body); },
    onRangeRendered: giveUpEditsQueueReadsLeft,
    onNearEnd: () => {
      // A list that is not shown (Settings is closed) has no place on the screen: it reads on once it is shown.
      if (body.getClientRects && !body.getClientRects().length) return;
      // A list still below the screen reads on once it scrolls into view.
      if (body.getBoundingClientRect().top > api.visibleBottom(body)) return;
      // While the queue opens at a change, its kinds read through its album first (findEditsQueueTarget): a read
      // ahead from the same place would take that read's place.
      if (key === 'flat' && editsQueueReadsFlat()) {
        if (!editsQueue.target && !editsQueue.onlySelected) void loadEditsQueueFlatMore();
        return;
      }
      // Of the selected changes alone, only a selected rest is read on.
      const reads = (kind) => !editsQueue.onlySelected || editsQueueSelectedRests().some((rest) => rest.kind === kind);
      const kinds = (key === 'flat' ? (editsQueue.kinds || []).map((entry) => entry.kind) : [key])
        .filter((kind) => !editsQueue.target?.kinds.includes(kind) && reads(kind));
      kinds.forEach((kind) => { void loadEditsQueueKindMore(kind, { ahead: true }); });
    },
  });
  editsQueue.lists.set(key, list);
  return list;
}

function editsQueueListRows(key) {
  const rows = key === 'flat' ? editsQueueFlatRows()
    : editsQueueOnlySelected(editsQueueShownRows(editsQueueKindRows(editsQueueGroup(key) || {})));
  return rows.map((row) => ({ ...row, key: row.id }));
}

// Every loaded change in the order the lists show them, mounted or not, and after each section's of a kind its rest
// not read yet; a closed kind shows none. The flat list is read from the top without a gap, so what stands between two
// of its rows is loaded: it names no rest.
function editsQueueRowOrder() {
  if (editsQueue.view === 'flat') return editsQueueListRows('flat').map((row) => row.id);
  return (editsQueue.kinds || []).filter((group) => editsQueueKindOpen(group.kind)).flatMap((group) => {
    const rows = editsQueueListRows(group.kind);
    return group.sections.flatMap((section) => [...rows.filter((row) => row.section === section).map((row) => row.id),
      ...[editsQueueRest(section, group.kind)].filter((rest) => rest && (!editsQueue.onlySelected || editsQueue.selected.has(rest.key)))
        .map((rest) => rest.key)]);
  });
}

// A page of a kind whose rest is selected: the changes it brought are selected each, and the rest is what follows them.
// One stored since the queue was read was not there to be selected.
function selectEditsQueueArrivedRows(section, kind, arrived) {
  const key = editsQueueRestKey(section, kind);
  if (!editsQueue.selected.has(key)) return;
  const ids = new Set(arrived.filter((row) => !row.late).map((row) => row.id));
  const selected = new Set(editsQueue.selected);
  editsQueueShownRows(editsQueueKindRows(editsQueueGroup(kind) || {}))
    .filter((row) => row.members.some((member) => ids.has(member.id))).forEach((row) => selected.add(row.id));
  if (!editsQueueRest(section, kind)) selected.delete(key);
  editsQueue.selected = selected;
  editsQueue.selection?.sync(selected);
}

// A page arrived: only its kind's rows change (in the flat view, the one list and its count).
function renderEditsQueueKind(kind, { ahead = false, reached = false } = {}) {
  if (state.utility.activeTab !== 'edits-queue') return;
  const detail = getUtilityModalElements().detail;
  const key = editsQueue.view === 'flat' ? 'flat' : kind;
  const list = editsQueue.lists.get(key);
  if (list) {
    // Rows read ahead at the end of the page's last list have nothing below to push.
    const last = key === 'flat' || editsQueue.kinds?.at(-1)?.kind === kind;
    const rows = editsQueueListRows(key);
    if (key !== 'flat') noteEditsQueueKindGiven(list, kind);
    // While the scroll bar is held every change of the list waits, not only rows read ahead.
    const held = editsQueueVirtualList()?.barHeld?.(editsQueue.drawn?.tables) === true;
    list.render(rows, '', { ahead: ahead || held, pushes: ahead && !last });
    const count = key === 'flat' ? detail?.querySelector?.('[data-edits-queue-flat-count]') : null;
    if (count) count.textContent = editsQueueChangeCount(editsQueueFlatCount(rows));
    moveEditsQueueLists(list);
    flashEditsQueueFoundRow();
    return;
  }
  const group = editsQueueGroup(kind);
  const api = editsQueueVirtualList();
  const slot = key === 'flat' || !group || !api ? null
    : detail?.querySelector?.(`[data-edits-queue-kind-body="${cssEscape(kind)}"]`);
  if (!slot) {
    renderUtilityEditsQueue();
    return;
  }
  // While the scroll bar is held, a kind's first rows outside the screen would only move it: they are listed after,
  // or as soon as the held bar brings the kind onto the screen.
  if (api.barHeld?.(slot) && !reached && !editsQueueKindInView(kind)) {
    listEditsQueueKindOnceReached(kind, slot, api);
    return;
  }
  // Listed on the screen under a held scroll bar, the rows take exactly the room the loading line held: the queue keeps
  // its length, and the bar stays under the hand. The kind takes its own height once the bar is let go.
  const room = api.barHeld?.(slot) ? slot.getBoundingClientRect().height : 0;
  // A kind opened, then scrolled past before its first page arrived.
  api.keepPlaceBelow(slot.closest('[data-edits-queue-kind-group]'), () => {
    slot.outerHTML = buildEditsQueueKindTableHtml(group);
    // Before its rows are measured: a queue too short for a moment would be scrolled back by the browser.
    if (room) keepEditsQueueKindRoom(kind, room, api);
    mountEditsQueueList(kind);
  }, { visibleTop: editsQueueVisibleTop() });
  moveEditsQueueLists(editsQueue.lists.get(kind));
  editsQueue.selection?.refreshRows();
  flashEditsQueueFoundRow();
}

function keepEditsQueueKindRoom(kind, room, api) {
  const body = getUtilityModalElements().detail?.querySelector?.(`[data-edits-queue-kind-body="${cssEscape(kind)}"]`);
  if (!body?.style) return;
  body.style.height = `${room}px`;
  body.style.overflow = 'clip';
  api.afterBarReleased(() => {
    if (!body.isConnected) return;
    api.keepPlaceBelow(body.closest('[data-edits-queue-kind-group]'), () => {
      body.style.height = '';
      body.style.overflow = '';
    }, { visibleTop: editsQueueVisibleTop() });
  });
}

// A kind whose first rows wait for the scroll bar to be let go (renderEditsQueueKind). The bar may be pulled on to
// that kind while it is still held: its rows are listed then, and the loading line never stays on the screen.
const editsQueueKindsWaiting = new Map();
function listEditsQueueKindOnceReached(kind, slot, api) {
  const before = editsQueueKindsWaiting.get(kind);
  if (before) {
    // The queue was drawn again meanwhile: the kind's place is another node now.
    before.disconnect?.();
    before.observe?.(slot);
    return;
  }
  const list = () => {
    const waiting = editsQueueKindsWaiting.get(kind);
    if (!waiting) return;
    editsQueueKindsWaiting.delete(kind);
    waiting.disconnect?.();
    renderEditsQueueKind(kind, { reached: true });
  };
  // Told once per crossing, and a fast pull may have left the kind again by then: it is listed all the same.
  const reached = typeof IntersectionObserver === 'function' ? new IntersectionObserver((entries) => {
    if (entries.some((entry) => entry.isIntersecting)) list();
  }) : {};
  editsQueueKindsWaiting.set(kind, reached);
  reached.observe?.(slot);
  api.afterBarReleased(list);
}

// Opening a collapsed kind mounts its rows, reading its first page in each section once; collapsing one leaves it out
// of the next first read. The browser also says "toggle" of every open kind a render puts on the page: nobody opened
// those, and their rows come by themselves (fillEditsQueueUnreadKinds).
function toggleEditsQueueKind(kind, open) {
  if (!open) {
    editsQueueClosedKinds().add(kind);
    return null;
  }
  if (editsQueueKindOpen(kind)) return null;
  editsQueueClosedKinds().delete(kind);
  mountEditsQueueList(kind);
  moveEditsQueueLists(editsQueue.lists.get(kind));
  return Promise.all((editsQueueGroup(kind)?.sections || []).map((section) => loadEditsQueueKindPage(section, kind, { asked: true })));
}

// The track tables' selection over every kind's rows; a selection change relabels the top pair in place.
function installEditsQueueSelection(root) {
  if (!root || typeof TrackSelectionController !== 'function') return;
  const listed = new Set(editsQueueListedRows().map((row) => row.id));
  editsQueue.selected = new Set([...editsQueue.selected].filter((id) => listed.has(id)));
  const selection = new TrackSelectionController(root, { rowKey: 'editsQueueRow', rowOrder: editsQueueRowOrder, onChange: (ids) => {
    if (editsQueue.selection !== selection) return;
    editsQueue.selected = new Set(ids);
    const detail = getUtilityModalElements().detail;
    const top = detail?.querySelector?.('[data-edits-queue-top]');
    // Of the selected changes alone, one no longer selected leaves the list.
    if (editsQueue.onlySelected) renderUtilityEditsQueue();
    if (top) top.innerHTML = buildEditsQueueTopActionsHtml();
    // During a search or a filter Write to files writes only selected changes.
    const write = editsQueueNarrowed() ? detail?.querySelector?.('[data-edits-queue-write-slot]') : null;
    if (write) write.outerHTML = buildEditsQueueWriteButtonHtml(canReviewMusicBrainzCorrections());
  } });
  selection.sync([...editsQueue.selected]);
  editsQueue.selection = selection;
}

// The queue's reads share the server with the rest of the app: two at most are on their way, however many kinds are
// open. The others wait their turn, the lowest rank first: what the user asked for, then the kinds on screen.
const EDITS_QUEUE_READS_AT_ONCE = 2;
const editsQueueTurns = { taken: 0, waiting: [] };

function endEditsQueueTurn() {
  const { waiting } = editsQueueTurns;
  if (!waiting.length) {
    editsQueueTurns.taken -= 1;
    return;
  }
  const ranks = waiting.map(({ rank }) => rank());
  waiting.splice(ranks.indexOf(Math.min(...ranks)), 1)[0].start();
}

async function readEditsQueueJson(url, rank = () => 0, signal = undefined) {
  if (editsQueueTurns.taken < EDITS_QUEUE_READS_AT_ONCE) editsQueueTurns.taken += 1;
  else await new Promise((start) => { editsQueueTurns.waiting.push({ rank, start }); });
  try {
    // Given up while it waited for its turn: it asks nothing.
    signal?.throwIfAborted();
    const response = await fetch(url, { headers: { Accept: 'application/json' }, signal });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload?.detail || 'Unavailable');
    return payload;
  } finally {
    endEditsQueueTurn();
  }
}

const editsQueuePageRank = (key, kind) => () => (editsQueue.asked.has(key) ? 0 : editsQueueKindInView(kind) ? 1 : 2);

function editsQueueKindInView(kind) {
  const place = getUtilityModalElements().detail?.querySelector?.(kind === 'flat' ? '#edits-queue-flat'
    : `[data-edits-queue-kind-body="${cssEscape(kind)}"]`);
  const box = place?.getBoundingClientRect?.();
  return Boolean(box) && box.bottom > editsQueueVisibleTop() && box.top < (editsQueueVirtualList()?.visibleBottom(place) ?? 0);
}

// The kinds' next pages read ahead of the user, by page: each is given up once its kind has left the screen, so the
// rows on screen now never wait for it. Scrolled back to, the kind asks again.
const editsQueueReadsAhead = new Map();

function giveUpEditsQueueReadsLeft() {
  editsQueueReadsAhead.forEach(({ kind, controller }, key) => {
    const shown = editsQueue.view === 'flat' ? 'flat' : kind;
    if (!editsQueue.asked.has(key) && !editsQueueKindInView(shown)) controller.abort();
  });
}

// A page read that fails is asked once more after a pause. Null when it is no longer wanted.
const EDITS_QUEUE_RETRY_PAUSE_MS = 1000;

async function readEditsQueuePage(wanted, read) {
  for (let again = false; ; again = true) {
    try {
      return await read();
    } catch (error) {
      if (!wanted()) return null;
      if (again) throw error;
      await new Promise((resume) => { setTimeout(resume, EDITS_QUEUE_RETRY_PAUSE_MS); });
      if (!wanted()) return null;
    }
  }
}

// The read under way for a page ends. One that failed says so in its kind, with Try again, and in no alert.
function endEditsQueuePageRead(key, failed = false) {
  editsQueue.asked.delete(key);
  editsQueue.pageReads.delete(key);
  editsQueueReadsAhead.delete(key);
  if (failed) editsQueue.unreadable.add(key);
  // Also after a page that came: the kind's other page may have failed while this one was read.
  showEditsQueueUnreadable(key);
}

// The page's address: both sections at once; collapsed kinds' first pages wait until they are opened. A search
// brings everything it found, whichever kinds are closed.
function editsQueueSectionUrl(collapsedKinds) {
  const collapsed = collapsedKinds.length && !editsQueue.query ? `&collapsed=${encodeURIComponent([...collapsedKinds].sort().join(','))}` : '';
  return `/api/musicbrainz/corrections/edits?section=all${collapsed}${editsQueueQueryParam()}`;
}

// A read while the search box holds something asks for the changes it finds; they come whole, with no further page. With
// a filter, any read asks for only its changes.
const editsQueueQueryParam = () => `${editsQueue.query ? `&query=${encodeURIComponent(editsQueue.query)}` : ''}${editsQueueFilterParam()}`;

// The page in one read of the corrections, with each open kind's first page. `render: false`: the caller renders the
// page itself, with the rows of the last read; every render builds and measures every open kind.
async function loadUtilityEditsQueue(force = false, options = {}) {
  if (editsQueue.loading) return editsQueue.loading;
  watchEditsQueueUnsavedSaves();
  if (!force && !editsQueue.failed && editsQueue.kinds) {
    applyEditsQueueUnsavedKind();
    if (options.render !== false) renderUtilityEditsQueue();
    return null;
  }
  if (options.render !== false) renderUtilityEditsQueue();
  const asked = editsQueueAskedWith();
  editsQueue.countsAsked += 1;
  // The flat list reads pages of its own: only the counts of the kinds are asked for.
  const closed = editsQueueReadsFlat() ? Object.keys(MUSICBRAINZ_CORRECTION_KINDS) : [...editsQueueClosedKinds()];
  const read = readEditsQueueJson(editsQueueSectionUrl(closed));
  const corrections = read.then((payload) => {
    // An answer to an older search is dropped: the read after it (refreshEditsQueueAfterChange) asks the new one.
    // So is one from before a change made meanwhile: it is read again below.
    if (asked !== editsQueueAskedWith() || editsQueue.outdated) return;
    editsQueue.failed = false;
    editsQueue.partial = payload.partial === true;
    applyEditsQueueCounts(payload);
  }, () => {
    // Nothing stored is shown without its read; only the device's own unsaved saves.
    Object.assign(editsQueue, { failed: true, sections: {}, kinds: [], pages: {}, writeCount: 0 });
    applyEditsQueueUnsavedKind();
  });
  editsQueue.loading = corrections.finally(() => {
    editsQueue.loading = null;
    if (editsQueue.outdated) {
      // A change made while this read was on its way (refreshEditsQueueAfterChange): read again, at once when the
      // queue is shown, else when it is next opened.
      editsQueue.outdated = false;
      if (state.utility.activeTab === 'edits-queue') {
        void loadUtilityEditsQueue(true);
        return;
      }
      editsQueue.kinds = null;
    }
    if (state.utility.activeTab === 'edits-queue') renderUtilityEditsQueue();
    if (editsQueue.target) editsQueue.finding = findEditsQueueTarget();
  });
  return editsQueue.loading;
}

// A change made outside the queue (an undo from Log History): read again at once when the queue is shown, else when it
// is next opened. A read already on its way may have started before the change: it is outdated when it ends.
function refreshEditsQueueAfterChange() {
  if (editsQueue.loading) {
    editsQueue.outdated = true;
    return editsQueue.loading;
  }
  if (state.utility.activeTab === 'edits-queue') return loadUtilityEditsQueue(true);
  editsQueue.kinds = null;
  return null;
}

// What became of approved releases found by sound, by album: 'saving' (it is being saved now: its row says so), 'held'
// (not saved after all: the row is as before) or 'left' (saved, or no longer suggested: the row leaves the open queue).
// All in place, with every loaded page kept. A row that left has the counts read; one that only says "Saving" reads
// nothing and draws its own kind alone.
function followEditsQueueSoundReleases(states) {
  const left = [...states.values()].includes('left');
  if (editsQueue.loading || !editsQueue.kinds || state.utility.activeTab !== 'edits-queue') {
    return left ? refreshEditsQueueAfterChange() : null;
  }
  const now = (row) => (row.kind === 'sound_release' ? states.get(row.album_key) : undefined);
  setEditsQueueRowsSaving((row) => (now(row) ? now(row) === 'saving' : row.saving === true));
  return left ? changeEditsQueueRows((row) => (now(row) === 'left' ? [] : [row])) : null;
}

// Which loaded rows are being saved now, as `saving(row)` says: each says "Saving" over itself until it is no longer.
// The flag stands on the row, so a row mounted later comes up with it. Reads nothing; draws only the kinds it changed.
function setEditsQueueRowsSaving(saving) {
  const kinds = new Set();
  Object.values(editsQueue.pages).forEach((page) => {
    page.rows.forEach((row, index) => {
      if (saving(row) === (row.saving === true)) return;
      const { saving: _was, ...rest } = row;
      page.rows[index] = row.saving ? rest : { ...rest, saving: true };
      kinds.add(row.kind);
    });
  });
  if (editsQueue.view === 'flat' ? kinds.size : false) renderEditsQueueKind('flat');
  else kinds.forEach((kind) => renderEditsQueueKind(kind));
}

function applyEditsQueueCounts(payload) {
  applyEditsQueueSections(payload);
  editsQueue.settings = payload.settings || {};
  const shownBefore = editsQueue.query || editsQueue.pagesAskedWith !== editsQueueAskedWith() ? {} : editsQueue.pages;
  editsQueue.pagesAskedWith = editsQueueAskedWith();
  editsQueue.pages = {};
  editsQueue.filled = new Set();
  editsQueue.unreadable.clear();
  editsQueue.inView = new Set();
  EDITS_QUEUE_SECTIONS.forEach((section) => Object.entries(payload.sections?.[section]?.pages || {}).forEach(([kind, page]) => {
    editsQueue.pages[`${section}:${kind}`] = { rows: editsQueuePageRows(page, section), nextAfter: page.next_after ?? null };
  }));
  // An open kind this answer lists without its rows (below the first screen) keeps the ones it showed, outdated, until
  // its own read brings the new ones (fillEditsQueueUnreadKinds): the list never empties while it is read again.
  EDITS_QUEUE_SECTIONS.forEach((section) => editsQueue.sections[section].forEach(({ kind }) => {
    const key = `${section}:${kind}`;
    const before = shownBefore[key];
    if (!before || editsQueue.pages[key] || !editsQueueKindOpen(kind)) return;
    editsQueue.pages[key] = before.outdated ? before : { rows: before.rows, nextAfter: null, outdated: true };
  }));
  // The flat list keeps its rows until its pages are read again (fillEditsQueueFlat).
  const flat = shownBefore[EDITS_QUEUE_FLAT_PAGE];
  if (flat) editsQueue.pages[EDITS_QUEUE_FLAT_PAGE] = { rows: flat.rows, nextAfter: null, outdated: true };
  applyEditsQueueUnsavedKind();
  applyEditsQueueWriteState(payload);
}

// Each kind once, waiting for approval first, its counts summed over the sections holding it; an album standing in both
// (in_both) is counted once.
function applyEditsQueueSections(payload) {
  EDITS_QUEUE_SECTIONS.forEach((section) => {
    editsQueue.sections[section] = Array.isArray(payload.sections?.[section]?.kinds) ? payload.sections[section].kinds : [];
  });
  editsQueue.writeCount = Number(payload.write_count || 0);
  editsQueue.seen = payload.seen || '';
  editsQueue.refreshing = payload.refreshing || null;
  editsQueue.flatReady = payload.flat_ready === true;
  editsQueue.statesReady = payload.states_ready === true;
  if (payload.choices?.length) editsQueue.choices = payload.choices;
  setEditsQueueDeciding(payload.deciding);
  editsQueue.measuring = payload.measuring || null;
  mergeEditsQueueKinds();
}

function mergeEditsQueueKinds() {
  const kinds = new Map();
  [...EDITS_QUEUE_SECTIONS, EDITS_QUEUE_DEVICE].forEach((section) => (editsQueue.sections[section] || []).forEach((group) => {
    const merged = kinds.get(group.kind) || { kind: group.kind, albums: 0, rows: 0, sections: [] };
    merged.albums = merged.albums === null || group.albums === null ? null : merged.albums + Number(group.albums || 0) - Number(group.in_both || 0);
    merged.rows += Number(group.rows || 0);
    merged.sections.push(section);
    kinds.set(group.kind, merged);
  }));
  editsQueue.kinds = [...kinds.values()];
  keepEditsQueueSelectedKinds();
}

// A page's albums' rows, each with its album's context and its own id.
function editsQueuePageRows(page, section) {
  return (page.albums || []).flatMap((album) => (album.rows || []).map((row) => {
    const listed = { ...row, section, album_key: album.album_key, album_title: album.album_title, artist_name: album.artist_name,
      sort_title: album.sort_title, source: album.source, release_mbid: album.release_mbid, discogs_release_id: album.discogs_release_id,
      track_count: album.track_count, folder_name: album.folder_name };
    return { ...listed, id: editsQueueRowId(listed) };
  }));
}

// Edit Tags saves the server never took (pending-tag-edits.js) are data corrections not yet written, and the
// user's own edits, already applied in the app: listed by their field's kind (every other field under Other tags)
// as applied rows of the device's own section, which no read returns. Write to files sends them again; Undo discards
// them. Their file paths stay on the device: each row names its track by place and title.
const EDITS_QUEUE_DEVICE = 'device';
const EDITS_QUEUE_UNSAVED_KINDS = Object.freeze({ title: 'track_title', album: 'album_title', artist: 'track_artist_renamed',
  album_artist: 'album_artist_renamed', year: 'original_year' });
const editsQueueUnsavedSaves = () => window.AlbumHavenPendingTagEdits?.unsaved?.() || [];

function editsQueueUnsavedRows(saves) {
  return saves.flatMap((save) => {
    const album = save.album || {};
    const tracks = Array.isArray(album.tracks) ? album.tracks : [];
    return Object.entries(save.updates || {}).flatMap(([path, fields]) => {
      const track = tracks.find((item) => item?.path === path) || {};
      // The values the tag editor started from (utility-loaders-and-cover-lookup.js).
      const before = typeof getTrackTagInitialValues === 'function' ? getTrackTagInitialValues(track, album) : track;
      // A tag the save leaves as it was (changed and changed back) is no change: it is not listed.
      return Object.entries(fields || {}).filter(([field, value]) => String(before[field] ?? '') !== String(value ?? '')).map(([field, value]) => {
        const row = { kind: EDITS_QUEUE_UNSAVED_KINDS[field] || 'other_tags', section: EDITS_QUEUE_DEVICE, save_id: save.id,
          state: 'applied', album_key: String(album.key || ''),
          album_title: String(album.name || ''), artist_name: String(album.album_artist || ''), track_count: tracks.length,
          field, disc_number: Number(track.disc_number || 0), track_number: Number(track.track_number || 0),
          track_title: String(track.title || ''), current_value: String(before[field] ?? ''),
          proposed_value: String(value ?? '') };
        return { ...row, id: `unsaved:${save.id}:${editsQueueRowId(row)}` };
      });
    });
  });
}

// The unsaved rows Undo all takes: of a filtered list, those of a save whose every row it shows.
function editsQueueShownUnsavedRows() {
  const rows = editsQueueUnsavedRows(editsQueueUnsavedSaves());
  const hidden = new Set(rows.filter((row) => !editsQueueFilterTakesUnsaved(row)).map((row) => row.save_id));
  return rows.filter((row) => !hidden.has(row.save_id));
}

// The unsaved saves join their kinds as the device's section; no read returns them.
function applyEditsQueueUnsavedKind() {
  Object.keys(editsQueue.pages).filter((key) => key.startsWith(`${EDITS_QUEUE_DEVICE}:`)).forEach((key) => { delete editsQueue.pages[key]; });
  const byKind = new Map();
  editsQueueUnsavedRows(editsQueueUnsavedSaves())
    .filter((row) => editsQueueFilterTakesUnsaved(row) && editsQueueSearchFinds([row.artist_name, row.album_title, row.track_title, row.current_value, row.proposed_value]))
    .forEach((row) => byKind.set(row.kind, [...(byKind.get(row.kind) || []), row]));
  editsQueue.sections[EDITS_QUEUE_DEVICE] = [...byKind].map(([kind, rows]) => {
    editsQueue.pages[`${EDITS_QUEUE_DEVICE}:${kind}`] = { rows, nextAfter: null };
    return { kind, albums: new Set(rows.map((row) => row.album_key)).size, rows: rows.length };
  });
  mergeEditsQueueKinds();
}

// A save that settles or is kept again while the Edits Queue is shown updates its rows in place.
function watchEditsQueueUnsavedSaves() {
  if (editsQueue.unsavedWatch) return;
  editsQueue.unsavedWatch = window.AlbumHavenPendingTagEdits?.subscribe?.(() => {
    if (state.utility.activeTab !== 'edits-queue' || !editsQueue.kinds) return;
    applyEditsQueueUnsavedKind();
    renderUtilityEditsQueue();
  }) || null;
}

// Write to files: the applied and approved rows, or the selected ones, are written one album at
// a time in the background. While a run goes the button counts it ("Writing… n of N") and its notification card
// shows it; a toast says when it ends. With writing turned off on the server the button stays, disabled, saying so.
const EDITS_QUEUE_WRITE_POLL_MS = 2000;
const editsQueueWrite = { enabled: false, run: null, timer: null };

function applyEditsQueueWriteState(payload) {
  if (typeof payload?.writes_enabled === 'boolean') editsQueueWrite.enabled = payload.writes_enabled;
  if (payload && 'write_run' in payload) setEditsQueueWriteRun(payload.write_run);
}

function getMusicBrainzWriteRuns() {
  return editsQueueWrite.run ? [editsQueueWrite.run] : [];
}

// A run that left an album, or broke off before its last one (broke_off).
function musicBrainzWriteRunIsPartial(run) {
  return Boolean(run.failed || run.broke_off);
}

function setEditsQueueWriteRun(run) {
  if (run?.running) scheduleEditsQueueWritePoll();
  if (JSON.stringify(run || null) === JSON.stringify(editsQueueWrite.run)) return;
  const wasRunning = editsQueueWrite.run?.running === true;
  editsQueueWrite.run = run || null;
  if (wasRunning && editsQueueWrite.run && !editsQueueWrite.run.running) {
    const { written, rows, failed } = editsQueueWrite.run;
    const partly = musicBrainzWriteRunIsPartial(editsQueueWrite.run);
    const left = failed ? ` ${failed} album${failed === 1 ? '' : 's'} could not be written.` : '';
    showToast(partly ? `Wrote ${written} of ${rows} changes to files.${left}`
      : `Wrote ${written} change${written === 1 ? '' : 's'} to files.`, partly ? 'warning' : 'success', 4000);
    if (state.utility.activeTab === 'edits-queue') void loadUtilityEditsQueue(true);
  }
  if (typeof renderCoverLookupDrawer === 'function') renderCoverLookupDrawer();
}

function scheduleEditsQueueWritePoll() {
  if (editsQueueWrite.timer) return;
  editsQueueWrite.timer = setTimeout(pollEditsQueueWriteRun, EDITS_QUEUE_WRITE_POLL_MS);
}

async function pollEditsQueueWriteRun() {
  editsQueueWrite.timer = null;
  try {
    const response = await fetch('/api/musicbrainz/corrections/write', { headers: { Accept: 'application/json' } });
    if (response.ok) applyEditsQueueWriteState(await response.json());
    else scheduleEditsQueueWritePoll();
  } catch {
    scheduleEditsQueueWritePoll();
  }
  // Only the button repaints while it writes; the listed rows stay as they are.
  const slot = getUtilityModalElements().detail?.querySelector?.('[data-edits-queue-write-slot]');
  if (slot && state.utility.activeTab === 'edits-queue') slot.outerHTML = buildEditsQueueWriteButtonHtml(canReviewMusicBrainzCorrections());
}

function buildEditsQueueWriteButtonHtml(reviewer) {
  const run = editsQueueWrite.run;
  const writing = run?.running === true;
  // Unsaved Edit Tags saves go again through Edit Tags, which this server's MusicBrainz writing does not gate.
  const unsaved = editsQueueUnsavedRows(editsQueueUnsavedSaves()).length;
  const count = editsQueue.writeCount + unsaved;
  const label = writing ? `Writing… ${run.written} of ${run.rows}` : `Write to files (${count})`;
  const reason = !editsQueueWrite.enabled && !unsaved ? 'Writing to files is turned off on this server.'
    : writing ? 'Files are being written.' : !count ? 'Nothing is waiting to be written.'
      // With nothing selected it writes all there is to write, not what a search or another filter shows.
      : editsQueue.selected.size ? '' : editsQueue.query ? 'Clear the search, or select the changes to write.'
        : editsQueueFilterOn() && !editsQueueShowsToBeWritten() ? 'Clear the filter, or select the changes to write.' : '';
  const button = ButtonComponent.renderButton({ label, variant: 'primary', size: 'small',
    disabled: Boolean(reason) || editsQueueBusy() || !reviewer, attributes: { 'data-edits-queue-write': '1' } });
  return `<span data-edits-queue-write-slot${reason ? ` title="${escapeHtml(reason)}"` : ''}>${button}</span>`;
}

const showEditsQueuePickLimit = () => showToast(
  `Select at most ${EDITS_QUEUE_PICK_LIMIT} changes to write, or clear the selection to write them all.`, 'warning', 3200);

// Reads the selected changes not read yet, so that each is named; false when a read failed.
async function readEditsQueueSelectedRests() {
  for (let [rest] = editsQueueSelectedRests(); rest; [rest] = editsQueueSelectedRests()) {
    const key = `${rest.section}:${rest.kind}`;
    const before = editsQueue.pages[key];
    await loadEditsQueueKindPage(rest.section, rest.kind, { more: Boolean(before && !before.outdated), asked: true });
    if (editsQueue.pages[key] === before) return false;
  }
  return true;
}

// The selected rows that Write to files writes (applied or approved), else every one.
async function startEditsQueueWrite() {
  const unread = editsQueueRestChanges(editsQueueSelectedRests());
  if (unread && unread + editsQueueSelectedRows().length > EDITS_QUEUE_PICK_LIMIT) {
    showEditsQueuePickLimit();
    return;
  }
  if (!await readEditsQueueSelectedRests()) {
    showToast('Some of the selected changes could not be loaded, so nothing was written. Try again.', 'error', 5000);
    return;
  }
  const chosen = editsQueueSelectedRows();
  // The unsaved Edit Tags saves go again through their own path (picked ones, else all), before the stored rows.
  const unsaved = chosen.length ? chosen.filter((row) => row.save_id) : editsQueueUnsavedRows(editsQueueUnsavedSaves());
  const saveIds = [...new Set(unsaved.map((row) => row.save_id))];
  if (saveIds.length) window.AlbumHavenPendingTagEdits?.resend?.(saveIds);
  const stored = chosen.filter((row) => !row.save_id);
  if (saveIds.length && (!editsQueueWrite.enabled || (chosen.length ? !stored.length : !editsQueue.writeCount))) {
    renderUtilityEditsQueue();
    return;
  }
  const picked = stored.filter((row) => row.state === 'applied' || row.state === 'approved');
  if (picked.length > EDITS_QUEUE_PICK_LIMIT) {
    showEditsQueuePickLimit();
    return;
  }
  const body = stored.length
    ? { rows: picked.map((row) => Object.fromEntries(EDITS_QUEUE_ROW_KEYS.map((key) => [key, row[key]]))) }
    : { all: true };
  if (body.rows && !body.rows.length) {
    showToast('The selected changes wait for approval: approve them first.', 'warning', 3200);
    return;
  }
  const payload = await sendEditsQueueChange('/api/musicbrainz/corrections/write', { method: 'POST', body: JSON.stringify(body) },
    'Writing to files could not start.');
  if (payload?.run) setEditsQueueWriteRun(payload.run);
  renderUtilityEditsQueue();
}

// The run's notification card: the shared card, dismissed once the run ends.
function buildMusicBrainzWriteCardHtml(run) {
  const running = run.running === true;
  const partly = musicBrainzWriteRunIsPartial(run);
  const stateClass = running ? 'is-running' : partly ? 'is-failed' : 'is-completed';
  // A failure leads, so a narrow drawer that cuts the line still shows it.
  const byline = running ? `${run.written} of ${run.rows} changes`
    : run.failed ? `${run.failed} album${run.failed === 1 ? '' : 's'} not written, ${run.written} of ${run.rows} changes written`
      : `${run.written} of ${run.rows} changes written`;
  const elapsed = formatCoverLookupTaskElapsedLabel({
    status: running ? 'running' : 'completed', created_at: run.started_at, finished_at: run.finished_at,
  });
  return buildNotificationTaskCardHtml({
    kind: 'musicbrainz_write', stateClass,
    openAttributes: 'data-open-musicbrainz-write-run="1"', openLabel: `Open the Edits Queue: ${byline}`,
    coverHtml: '<span class="cover-lookup-task-cover is-placeholder" aria-hidden="true"></span>',
    byline, statusLabel: running ? 'Writing' : partly ? 'Partly written' : 'Written',
    elapsedHtml: elapsed ? `<span class="cover-lookup-task-elapsed ${running ? 'is-active' : stateClass}">${escapeHtml(elapsed)}</span>` : '',
    actionsHtml: running ? '' : ButtonComponent.renderActionButton({
      icon: 'delete', semantic: 'destructive', ariaLabel: 'Delete notification', title: 'Delete notification',
      className: 'cover-lookup-task-clear', attributes: { 'data-dismiss-musicbrainz-write-run': String(run.id) },
    }),
    progress: running ? Math.round((run.written / Math.max(1, run.rows)) * 100) : 100,
  });
}

// The write run's card in the notification drawer: its delete button, and opening it shows the Edits Queue.
function handleMusicBrainzWriteCardEvent(event) {
  const target = event.target;
  const dismiss = target?.closest?.('[data-dismiss-musicbrainz-write-run]');
  if (dismiss && event.type === 'click') {
    event.preventDefault();
    event.stopPropagation();
    void dismissMusicBrainzWriteRun(dismiss.getAttribute('data-dismiss-musicbrainz-write-run'));
    return true;
  }
  const open = target?.closest?.('[data-open-musicbrainz-write-run]');
  if (!open || (event.type === 'keydown' && event.key !== 'Enter' && event.key !== ' ')) return false;
  if (event.type !== 'click' && event.type !== 'keydown') return false;
  event.preventDefault();
  state.coverLookup.drawerOpen = false;
  renderCoverLookupDrawer();
  setUtilityActiveTab('edits-queue');
  openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: true });
  return true;
}

async function dismissMusicBrainzWriteRun(runId) {
  const previous = editsQueueWrite.run;
  editsQueueWrite.run = null;
  renderCoverLookupDrawer({ preserveInteraction: false });
  try {
    const response = await fetch(`/api/musicbrainz/corrections/write/${encodeURIComponent(runId)}/dismiss`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: '{}',
    });
    if (!response.ok) throw new Error('Failed to delete notification.');
  } catch (error) {
    editsQueueWrite.run = previous;
    renderCoverLookupDrawer({ preserveInteraction: false });
    showToast(editsQueueFailureText(error, 'Failed to delete notification.'), 'error', 2800);
  }
}

// The matcher's notification: albums with a change waiting for approval, brought to a reviewer by the drawer's
// lookups read. Opening it shows Problematic Files filtered to Data Correction Needed; delete dismisses it until a
// refresh finds a new change waiting.
const matcherNotice = { notice: null };

function applyMatcherNotice(notice) {
  const next = notice && Number(notice.albums) > 0 && canReviewMusicBrainzCorrections() ? notice : null;
  if (JSON.stringify(next) === JSON.stringify(matcherNotice.notice)) return;
  matcherNotice.notice = next;
  if (typeof renderCoverLookupDrawer === 'function') renderCoverLookupDrawer();
}

function getMusicBrainzMatcherNotices() {
  return matcherNotice.notice ? [matcherNotice.notice] : [];
}

function formatMatcherNoticeAge(raisedAt, nowMs = Date.now()) {
  const minutes = Math.floor(Math.max(0, nowMs - Date.parse(raisedAt)) / 60000);
  if (!Number.isFinite(minutes)) return '';
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  return minutes < 1440 ? `${Math.floor(minutes / 60)} h ago` : `${Math.floor(minutes / 1440)} d ago`;
}

function buildMusicBrainzMatcherNoticeCardHtml(notice) {
  const albums = Number(notice.albums) || 0;
  const age = formatMatcherNoticeAge(notice.raised_at);
  return buildNotificationTaskCardHtml({
    kind: 'matcher_tags', stateClass: 'is-completed',
    openAttributes: 'data-open-musicbrainz-matcher-notice="1"',
    openLabel: `Open Problematic Files: ${MUSICBRAINZ_DATA_CORRECTION_LABEL}`,
    coverHtml: '<span class="cover-lookup-task-cover is-placeholder" aria-hidden="true"></span>',
    byline: `${albums} album${albums === 1 ? ' differs' : 's differ'} from MusicBrainz`,
    statusLabel: MUSICBRAINZ_DATA_CORRECTION_LABEL,
    elapsedHtml: age ? `<span class="cover-lookup-task-elapsed is-completed">${escapeHtml(age)}</span>` : '',
    actionsHtml: ButtonComponent.renderActionButton({
      icon: 'delete', semantic: 'destructive', ariaLabel: 'Delete notification', title: 'Delete notification',
      className: 'cover-lookup-task-clear', attributes: { 'data-dismiss-musicbrainz-matcher-notice': '1' },
    }),
    progress: 100,
  });
}

function handleMusicBrainzMatcherNoticeEvent(event) {
  const target = event.target;
  if (target?.closest?.('[data-dismiss-musicbrainz-matcher-notice]') && event.type === 'click') {
    event.preventDefault();
    event.stopPropagation();
    void dismissMusicBrainzMatcherNotice();
    return true;
  }
  if (!target?.closest?.('[data-open-musicbrainz-matcher-notice]')) return false;
  if (event.type !== 'click' && !(event.type === 'keydown' && (event.key === 'Enter' || event.key === ' '))) return false;
  event.preventDefault();
  state.coverLookup.drawerOpen = false;
  renderCoverLookupDrawer();
  setUtilityActiveTab('problematic-files');
  openUtilityModal({ resetSearch: true, resetSelection: true, forceLoad: true });
  // After the reset, before the load it schedules: the albums waiting for approval alone.
  state.utility.selectedProblemFilters = [normalizeProblemFilterReason(MUSICBRAINZ_DATA_CORRECTION_LABEL)];
  return true;
}

async function dismissMusicBrainzMatcherNotice() {
  const previous = matcherNotice.notice;
  matcherNotice.notice = null;
  renderCoverLookupDrawer({ preserveInteraction: false });
  try {
    const response = await fetch('/api/musicbrainz/corrections/notice/dismiss', {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: '{}',
    });
    if (!response.ok) throw new Error('Failed to delete notification.');
  } catch (error) {
    matcherNotice.notice = previous;
    renderCoverLookupDrawer({ preserveInteraction: false });
    showToast(editsQueueFailureText(error, 'Failed to delete notification.'), 'error', 2800);
  }
}

const EDITS_QUEUE_PAGE_SIZE = 50;
// Where the server ends a page (EDITS_QUEUE_PAGE_ROWS in musicbrainz_corrections.py).
const EDITS_QUEUE_PAGE_ROWS = 50;

// `asked`: by the user, so read first. No other read asks again for a page that failed: that waits for Try again.
function loadEditsQueueKindPage(section, kind, { more = false, through = '', ahead = false, asked = Boolean(through) } = {}) {
  const key = `${section}:${kind}`;
  const previous = editsQueue.pages[key] || null;
  // One read at a time per kind and section; one with no page left (or, opening, one already here) asks nothing.
  if (editsQueue.pageReads.has(key)) {
    if (asked) editsQueue.asked.add(key);
    return editsQueue.pageReads.get(key);
  }
  if (more ? !previous || previous.nextAfter === null : previous && !previous.outdated) return Promise.resolve();
  if (!asked && editsQueue.unreadable.has(key)) return Promise.resolve();
  if (asked) editsQueue.asked.add(key);
  setEditsQueueUnreadable(key, false);
  const after = more ? `&after=${encodeURIComponent(previous.nextAfter)}` : '';
  // Read through an album (findEditsQueueTarget), the page says whether it reached it.
  // A reload while it is on its way replaces the kind's rows: this page no longer follows them.
  const askedWith = editsQueueAskedWith();
  const follows = () => (editsQueue.pages[key] || null) === previous && askedWith === editsQueueAskedWith();
  const controller = ahead ? new AbortController() : null;
  if (ahead) editsQueueReadsAhead.set(key, { kind, controller });
  const read = readEditsQueuePage(() => follows() && !controller?.signal.aborted && state.utility.activeTab === 'edits-queue',
    () => readEditsQueueJson(`/api/musicbrainz/corrections/edits/${encodeURIComponent(kind)}?section=${section}${after}&limit=${EDITS_QUEUE_PAGE_SIZE}${
      through ? `&through=${encodeURIComponent(through)}` : ''}${editsQueue.seen ? `&seen=${encodeURIComponent(editsQueue.seen)}` : ''}${editsQueueFilterParam()}`,
    editsQueuePageRank(key, kind), controller?.signal))
    .then((payload) => {
      if (!payload || !follows()) return;
      const arrived = editsQueuePageRows(payload, section);
      editsQueue.pages[key] = { rows: joinEditsQueueRows(more ? previous.rows : [], arrived), nextAfter: payload.next_after ?? null,
        reached: through && payload.reached === true ? through : null };
      selectEditsQueueArrivedRows(section, kind, arrived);
      renderEditsQueueKind(kind, { ahead });
    }).then(() => endEditsQueuePageRead(key), () => endEditsQueuePageRead(key, true));
  editsQueue.pageReads.set(key, read);
  // What the kind's other page said waits for this one.
  showEditsQueueUnreadable(key);
  return read;
}

// A page of the flat list after the cursor `after`, or its first one.
function readEditsQueueFlatPage(after, through) {
  return readEditsQueueJson(`/api/musicbrainz/corrections/flat?limit=${EDITS_QUEUE_PAGE_SIZE}${
    after ? `&after=${encodeURIComponent(after)}` : ''}${through ? `&through=${encodeURIComponent(through)}` : ''}${editsQueueFilterParam()}`,
  editsQueuePageRank(EDITS_QUEUE_FLAT_PAGE, 'flat'))
    .then((payload) => ({ rows: (payload.albums || []).flatMap((album) => editsQueuePageRows({ albums: [album] }, album.section)),
      nextAfter: payload.next_after ?? null, reached: payload.reached === true }));
}

// An album renamed while the list is read, or a change that moved in it, may come again on a later page: the list keeps
// the row it shows.
function joinEditsQueueRows(rows, arrived) {
  const ids = new Set(rows.map((row) => row.id));
  return [...rows, ...arrived.filter((row) => !ids.has(row.id))];
}

function loadEditsQueueFlatMore({ through = '', asked = Boolean(through) } = {}) {
  const key = EDITS_QUEUE_FLAT_PAGE;
  const page = editsQueue.pages[key];
  if (editsQueue.pageReads.has(key)) {
    if (asked) editsQueue.asked.add(key);
    return editsQueue.pageReads.get(key);
  }
  if (!page || page.outdated || page.nextAfter === null) return Promise.resolve();
  if (!asked && editsQueue.unreadable.has(key)) return Promise.resolve();
  if (asked) editsQueue.asked.add(key);
  setEditsQueueUnreadable(key, false);
  // The list read again meanwhile: this page no longer follows its rows.
  const askedWith = editsQueueAskedWith();
  const follows = () => editsQueue.pages[key] === page && askedWith === editsQueueAskedWith();
  const read = readEditsQueuePage(() => follows() && state.utility.activeTab === 'edits-queue',
    () => readEditsQueueFlatPage(page.nextAfter, through)).then((next) => {
    if (!next || !follows()) return;
    editsQueue.pages[key] = { rows: joinEditsQueueRows(page.rows, next.rows), nextAfter: next.nextAfter,
      reached: through && next.reached ? through : null };
    if (editsQueue.view === 'flat') renderEditsQueueKind('flat', { ahead: !through });
  }).then(() => endEditsQueuePageRead(key), () => endEditsQueuePageRead(key, true));
  editsQueue.pageReads.set(key, read);
  return read;
}

// What the reader has scrolled down around ``node``: the page's own scroller, whichever that is. None at the top.
function editsQueueScroller(node) {
  let scroller = node?.parentElement;
  while (scroller && !(scroller.scrollTop > 0)) scroller = scroller.parentElement;
  return scroller || null;
}

// The flat list's first row on screen, below the pinned controls, once the reader has scrolled down: where it stands,
// to stay there while the list is drawn or read again.
function editsQueueFlatPlace() {
  const row = [...(getUtilityModalElements().detail?.querySelectorAll?.('#edits-queue-flat [data-edits-queue-row]') || [])]
    .find((node) => node.getBoundingClientRect().bottom > editsQueueVisibleTop());
  const scroller = editsQueueScroller(row);
  if (!scroller) return null;
  const id = row.getAttribute('data-edits-queue-row');
  const rows = editsQueueListRows('flat');
  const index = rows.findIndex((entry) => entry.id === id);
  return { id, index, albumKey: rows[index]?.album_key, top: row.getBoundingClientRect().top, scroller };
}

// The flat list takes its pages from the top, as far as the reader has come, and shows them at once in place of the
// rows it had: those of the kinds before the order was stored, or its own from before the queue was read again.
async function fillEditsQueueFlat({ asked = false } = {}) {
  const key = EDITS_QUEUE_FLAT_PAGE;
  const before = editsQueue.pages[key];
  if (editsQueue.pageReads.has(key) || (before && !before.outdated) || editsQueue.filled.has(key)) return;
  editsQueue.filled.add(key);
  if (asked) editsQueue.asked.add(key);
  setEditsQueueUnreadable(key, false);
  const filled = editsQueue.filled;
  // Left, or read again meanwhile: that read fills the list itself.
  const wanted = () => editsQueue.filled === filled && state.utility.activeTab === 'edits-queue' && editsQueueReadsFlat();
  const read = (async () => {
    let page = { rows: [], nextAfter: '' };
    for (;;) {
      const place = editsQueueFlatPlace();
      const { nextAfter } = page;
      const next = await readEditsQueuePage(wanted, () => readEditsQueueFlatPage(nextAfter, place?.albumKey));
      if (!next || !wanted()) {
        filled.delete(key);
        return;
      }
      page = { rows: joinEditsQueueRows(page.rows, next.rows), nextAfter: next.nextAfter };
      if (page.nextAfter === null || !place || next.reached) break;
    }
    // These rows take the place of others: not while the scroll bar is held.
    const api = editsQueueVirtualList();
    if (api?.barHeld?.(editsQueue.drawn?.tables)) {
      await new Promise((released) => { api.afterBarReleased(released); });
      if (!wanted()) {
        filled.delete(key);
        return;
      }
    }
    const place = editsQueueFlatPlace();
    editsQueue.pages[key] = page;
    renderEditsQueueKind('flat');
    keepEditsQueueFlatPlace(place);
  })().then(() => endEditsQueuePageRead(key), () => endEditsQueuePageRead(key, true));
  editsQueue.pageReads.set(key, read);
  await read;
  // A read of the queue that came meanwhile found this one on its way.
  if (editsQueue.filled !== filled && state.utility.activeTab === 'edits-queue' && editsQueueReadsFlat()) void fillEditsQueueFlat();
}

function keepEditsQueueFlatPlace(place) {
  if (!place) return;
  const list = editsQueue.lists.get('flat');
  // The row may have joined others or left: its album's first row stands for it, or the row now in its place.
  const rows = editsQueueListRows('flat');
  const row = rows.find((entry) => entry.id === place.id) || rows.find((entry) => entry.album_key === place.albumKey)
    || rows[Math.min(place.index, rows.length - 1)];
  if (!list || !row) return;
  list.reveal(row.id);
  const node = getUtilityModalElements().detail.querySelector(`[data-edits-queue-row="${cssEscape(row.id)}"]`);
  if (!node) return;
  place.scroller.scrollTop += node.getBoundingClientRect().top - place.top;
  list.sync();
}

// The buttons as they are now, without touching a row that did not change.
function refreshEditsQueueButtons() {
  if (state.utility.activeTab !== 'edits-queue') return;
  const tables = editsQueueDrawnTables();
  if (tables) updateEditsQueueControls(tables);
  else renderUtilityEditsQueue();
}

// What a failed press says: the server's own words, or `own` where no answer came. The browser's text for a lost
// connection (a TypeError, "Failed to fetch") is never shown.
const editsQueueFailureText = (error, own) => (error?.name === 'TypeError' ? own : error?.message || own);

// `hold`: what waits for the answer (editsQueue.busy), or nothing when the caller holds its own rows.
async function sendEditsQueueChange(url, options, failure, hold = 'controls') {
  if (hold) {
    editsQueue.busy = hold;
    refreshEditsQueueButtons();
  }
  try {
    const response = await fetch(url, { ...options, headers: { 'Content-Type': 'application/json', Accept: 'application/json' } });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload?.detail || failure);
    return payload;
  } catch (error) {
    showToast(editsQueueFailureText(error, failure), 'error', 3200);
    return null;
  } finally {
    if (hold) editsQueue.busy = '';
  }
}

// The changes' own buttons wait until the returned release; every other row can be decided meanwhile.
function holdEditsQueueRows(rows) {
  const ids = rows.map((row) => row.id).filter((id) => !editsQueue.waiting.has(id));
  ids.forEach((id) => editsQueue.waiting.add(id));
  refreshEditsQueueButtons();
  return () => ids.splice(0).forEach((id) => editsQueue.waiting.delete(id));
}

// The queue read again after a change; a read already on its way may have started before it.
const readEditsQueueAgain = () => (editsQueue.loading ? refreshEditsQueueAfterChange() : loadUtilityEditsQueue(true));

async function setEditsQueueAutoSubmit(on) {
  const payload = await sendEditsQueueChange('/api/musicbrainz/corrections/settings',
    { method: 'PUT', body: JSON.stringify({ auto_submit_bulks: on }) }, 'Auto submit bulks could not be saved.');
  // A saved setting answers with its own fields: the rest (the library's conversion format) stay as read.
  if (payload?.settings) editsQueue.settings = { ...editsQueue.settings, ...payload.settings };
  renderUtilityEditsQueue();
}

// Approve (or, on a solid Approve, clear the approval) or undo rows: the given ones, each in its own section, or with
// none all of the queue, as one run in the background (Approve: the changes waiting for approval). Remembered. A
// decision on given rows updates them in place and rereads only the counts.
// The route takes at most EDITS_QUEUE_PICK_LIMIT rows a request; a larger selection goes in turns.
const EDITS_QUEUE_PICK_LIMIT = 500;

// An album's title and its edition are decided together whatever the action, in one section and each while it stands where
// the action starts.
const EDITS_QUEUE_TITLE_FIELDS = ['album', 'edition'];
const EDITS_QUEUE_DECIDED_STATES = { approve: ['pending'], unapprove: ['approved'], undo: ['pending', 'approved', 'applied'], redo: ['undone'] };

// What a change that left its album's proposals (its tag or its release changed since) answers to Redo.
const EDITS_QUEUE_NOT_SUGGESTED = 'This change is no longer suggested, nothing to redo.';

// A row of an album's track order stands for the whole order: its listed rows go and update together. So do an
// album's title and its edition. Every other field is decided alone.
function editsQueueWithWholeSets(rows, action) {
  const keys = (own) => new Set(rows.filter(own).map((row) => row.album_key));
  const orders = keys((row) => row.kind === 'track_order');
  const titleRow = (row) => EDITS_QUEUE_TITLE_FIELDS.includes(row.field) && !row.track_number && !row.save_id
    && EDITS_QUEUE_DECIDED_STATES[action].includes(row.state);
  const place = (row) => JSON.stringify([row.album_key, row.section]);
  const titles = new Set(rows.filter(titleRow).map(place));
  if (!orders.size && !titles.size) return rows;
  const ids = new Set(rows.map((row) => row.id));
  return [...rows, ...editsQueueListedRows().filter((row) => !ids.has(row.id)
    && ((row.kind === 'track_order' && orders.has(row.album_key))
      || (titleRow(row) && titles.has(place(row)))))];
}

// Whether deciding `rows` moves an album's changes to another kind: its album artist and its tracks' artists change
// from one name to one other name and only a part of them is decided, so they join or part (the server's kinds). So do
// its title and its edition of another kind, where only one of them is. A joined disc's folder goes by the title and the
// year its album shows: once one of them is decided, its row may have another name.
function editsQueueRegroups(rows, ids) {
  const named = new Set(rows.filter((row) => ['album', 'year'].includes(row.field)).map((row) => row.album_key));
  if (named.size && editsQueueListedRows().some((row) => editsQueueIsDiscFolder(row) && named.has(row.album_key))) return true;
  const titles = new Map(rows.filter((row) => EDITS_QUEUE_TITLE_FIELDS.includes(row.field)).map((row) => [row.album_key, row]));
  const parts = (row, other) => Boolean(other) && row.field !== other.field && row.kind !== other.kind;
  if (titles.size && editsQueueListedRows().some((row) => !ids.has(row.id) && !row.track_number && !row.save_id
    && EDITS_QUEUE_TITLE_FIELDS.includes(row.field) && parts(row, titles.get(row.album_key)))) return true;
  const artist = (row) => row.field === 'artist' || row.field === 'album_artist';
  const change = (row) => JSON.stringify([row.album_key, row.current_value, row.proposed_value]);
  const decided = new Map(rows.filter(artist).map((row) => [change(row), row]));
  return decided.size > 0 && editsQueueListedRows().some((row) => artist(row) && !ids.has(row.id)
    && decided.has(change(row)) && (row.artists_joined || row.field !== decided.get(change(row)).field));
}

// `splitFormat`: the format an album in one file's Split dialog named, kept with its approval. `rests`: selected
// changes not read yet, decided after the picked ones as one run in the background.
async function decideEditsQueueRows(action, picked = null, { splitFormat = null, rests = [] } = {}) {
  const whole = picked && editsQueueWithWholeSets(picked, action);
  const rows = whole && action === 'approve' ? await editsQueueRowsWithFolders(whole) : whole;
  // Undo on an unanswered save discards it: the app rereads the tags the library holds.
  const discarded = action !== 'undo' ? [] : [...new Set((rows || editsQueueShownUnsavedRows())
    .filter((row) => row.save_id).map((row) => row.save_id))];
  discarded.forEach((id) => window.AlbumHavenPendingTagEdits?.discard?.(id));
  // Nothing stored to decide: only the discarded saves leave the list.
  const showDiscarded = () => {
    if (!discarded.length) return;
    editsQueue.selected = new Set();
    applyEditsQueueUnsavedKind();
    renderUtilityEditsQueue();
  };
  const filter = editsQueueFilterOn() ? { filter: editsQueueFilterBody() } : {};
  if (!rows) {
    if (!EDITS_QUEUE_SECTIONS.some((section) => (action === 'undo' || section === 'review') && (editsQueue.sections[section] || []).length)) {
      showDiscarded();
      return;
    }
    const started = await sendEditsQueueChange(`/api/musicbrainz/corrections/rows/${action}`, { method: 'POST',
      body: JSON.stringify({ all: true, ...filter }) }, 'The change could not be saved.', 'queue');
    if (started) editsQueue.selected = new Set();
    if (started?.run) {
      setEditsQueueDeciding(started.run);
      renderUtilityEditsQueue();
    } else await loadUtilityEditsQueue(true);
    return;
  }
  const bodies = [];
  EDITS_QUEUE_SECTIONS.forEach((section) => {
    const own = rows.filter((row) => row.section === section);
    for (let start = 0; start < own.length; start += EDITS_QUEUE_PICK_LIMIT) {
      bodies.push({ section, rows: own.slice(start, start + EDITS_QUEUE_PICK_LIMIT)
        .map((row) => Object.fromEntries(EDITS_QUEUE_ROW_KEYS.map((key) => [key, row[key]]))),
        ...(splitFormat ? { split_format: splitFormat } : {}) });
    }
  });
  if (!bodies.length && !rests.length) {
    showDiscarded();
    return;
  }
  const release = holdEditsQueueRows(rows);
  try {
    await sendEditsQueueDecisions(action, rows, bodies, rests, release);
  } finally {
    release();
    refreshEditsQueueButtons();
  }
}

// The decisions of decideEditsQueueRows, a request a body, then what the queue shows after them.
async function sendEditsQueueDecisions(action, rows, bodies, rests, release) {
  const ids = new Set(rows.map((row) => row.id));
  // The selection these rows were decided from is done with; one made elsewhere stays.
  const chosen = editsQueueSelectedRows().some((row) => ids.has(row.id)) ? [...editsQueue.selected] : [];
  // Read beside the decision, so the row waits for no second answer. One that fails: the queue is read again.
  const placed = ['redo', 'approve'].includes(action) && !rests.length
    ? readEditsQueueDecidedPlace(rows.map((row) => editsQueueDecidedRow(row, action)), rows).catch(() => null) : false;
  let sent = 0;
  let decided = 0;
  for (const body of bodies) {
    const answer = await sendEditsQueueChange(`/api/musicbrainz/corrections/rows/${action}`, { method: 'POST',
      body: JSON.stringify(body) }, 'The change could not be saved.', '');
    if (!answer) {
      // Turns already sent are saved: show what is stored.
      if (sent) await readEditsQueueAgain();
      return;
    }
    sent += 1;
    decided += Number(answer.decided || 0);
  }
  if (rests.length) {
    const started = await sendEditsQueueChange(`/api/musicbrainz/corrections/rows/${action}`, { method: 'POST',
      body: JSON.stringify({ seen: editsQueue.seen, ...(editsQueueFilterOn() ? { filter: editsQueueFilterBody() } : {}), rests: rests.map(({ section, kind, after, changes }) => ({ section, kind, after,
        // Of the read ones only what this action could still decide: the run counts no others.
        before: (editsQueue.pages[`${section}:${kind}`]?.rows || []).filter((row) => !row.late && !ids.has(row.id)
          && EDITS_QUEUE_DECIDED_STATES[action].includes(row.state)).length, changes })) }) }, 'The change could not be saved.', 'queue');
    if (started) editsQueue.selected = new Set();
    if (started?.run) {
      // The queue is read again when the run ends.
      setEditsQueueDeciding(started.run);
      renderUtilityEditsQueue();
    } else await loadUtilityEditsQueue(true);
    return;
  }
  chosen.forEach((id) => editsQueue.selected.delete(id));
  if (!decided) showToast(action === 'redo' ? EDITS_QUEUE_NOT_SUGGESTED : 'The change could not be saved.', action === 'redo' ? 'info' : 'error', 3200);
  const place = await placed;
  // Read again: a change that is no longer suggested, one whose place is not known, an untagged folder's album or
  // artist: decided for one song, it is decided for all of them, and one waiting again of which only the server knows
  // whether the app shows it.
  // Nothing decided: the rows show what is stored, never a state the server did not take.
  const moved = !decided || (rows.some((row) => row.kind === 'loose_track') && decided > rows.length)
    || place === null || (action === 'redo' && decided < rows.length)
    || (action === 'unapprove' && rows.some((row) => row.shown_unknown));
  // A decided row keeps its place with its new state and button, also where the filter no longer lists that state:
  // the filter takes it with the next read of the queue. Only one that a decision moves to the other section goes
  // there; a change undone while it waited stays under the waiting ones.
  const decidedRow = (row) => editsQueueDecidedRow(row, action);
  const regroups = !moved && editsQueueRegroups(rows, ids);
  if (moved || regroups) {
    // Its album's changes join or part, so the queue is read again. Under a filter that read lists the decided rows
    // only while it still takes their state: they are put back where they stood.
    const places = regroups && editsQueueFilterOn() ? editsQueueDecidedPlaces(ids, decidedRow) : [];
    await readEditsQueueAgain();
    putEditsQueueRowsBack(places);
    return;
  }
  await changeEditsQueueRows((row) => (ids.has(row.id) ? [decidedRow(row)] : [row]), release, place, rows.map(decidedRow));
}

// Where each decided row stands, as it is once decided: its page, and the row listed before it there.
function editsQueueDecidedPlaces(ids, decided) {
  return Object.entries(editsQueue.pages).flatMap(([key, page]) => (page.rows || []).flatMap((row, at) => (
    ids.has(row.id) ? [{ key, row: decided(row), after: page.rows[at - 1]?.id ?? null }] : [])));
}

// After the queue was read again: each of those rows the read no longer lists stands in its page again, behind the row
// it followed (first, where that one is gone), until the next read of the queue. Its kind is listed again for it.
function putEditsQueueRowsBack(places) {
  const listed = new Set(Object.values(editsQueue.pages).flatMap((page) => (page.rows || []).map((row) => row.id)));
  const back = places.filter(({ row }) => !listed.has(row.id));
  back.forEach(({ key, row, after }) => {
    if (!editsQueue.pages[key]) {
      if (key === EDITS_QUEUE_FLAT_PAGE) return;
      editsQueue.sections[row.section] = [...(editsQueue.sections[row.section] || []), { kind: row.kind, albums: 0, rows: 0 }];
      editsQueue.pages[key] = { rows: [], nextAfter: null };
    }
    const page = editsQueue.pages[key];
    const at = page.rows.findIndex((other) => other.id === after) + 1;
    page.rows = [...page.rows.slice(0, at), row, ...page.rows.slice(at)];
  });
  if (!back.length) return;
  mergeEditsQueueKinds();
  renderUtilityEditsQueue();
}

// A redone change as the server stores it: an automatic one is applied again, one that needed approval is approved, and
// a split or a conversion waits for its own dialog.
const editsQueueRedoneState = (row) => (row.mode === 'auto' ? 'applied' : ['split', 'convert'].includes(row.field) ? 'pending' : 'approved');

// Where changes go that a decision moves to the other section (`decided`: the `rows` as they are then): in their kind's
// page of it, in the server's own order, before the album listed after their own one (`before`), read by the place of
// their album. False: they move nowhere, or stand beside others of their album. Null: rows of several albums or kinds to
// place; the queue is read again for those.
async function readEditsQueueDecidedPlace(decided, rows) {
  const moving = decided.filter((row, index) => row.section !== rows[index].section);
  if (!moving.length) return false;
  const [{ section }] = moving;
  if (moving.some((row) => row.album_key !== moving[0].album_key || row.section !== section)) return null;
  const [kind, ...others] = [...new Set(moving.map((row) => row.kind))].filter((name) => {
    const listed = editsQueue.pages[`${section}:${name}`]?.rows || [];
    return listed.length && !listed.some((row) => row.album_key === moving[0].album_key);
  });
  if (!kind) return false;
  if (others.length) return null;
  const after = encodeURIComponent(JSON.stringify([moving[0].sort_title, moving[0].album_key]));
  const next = await readEditsQueueJson(`/api/musicbrainz/corrections/edits/${encodeURIComponent(kind)}?section=${section}&after=${after}&limit=1${
    editsQueueFilterParam()}`);
  return { kind, before: next.albums?.[0]?.album_key ?? null };
}

// Whether a change of an album is listed before another one of it.
function editsQueueRowComesFirst(row, other) {
  const place = (item) => [Number(item.disc_number || 0), Number(item.track_number || 0), item.field];
  const [a, b] = [place(row), place(other)];
  const index = a.findIndex((value, at) => value !== b[at]);
  return index >= 0 && a[index] < b[index];
}

// The rows now of the other section, from their kind's page of the one to its page of the other: beside the others of
// their album, or before the album `place` names; else after the rows read so far (a later page that brings one again
// adds nothing). The flat list keeps them where they are.
function moveEditsQueueRowsBetweenSections(place) {
  const moved = new Map();
  EDITS_QUEUE_SECTIONS.forEach((section) => (editsQueue.sections[section] || []).forEach(({ kind }) => {
    const page = editsQueue.pages[`${section}:${kind}`];
    const left = (page?.rows || []).filter((row) => row.section !== section);
    if (!left.length) return;
    page.rows = page.rows.filter((row) => row.section === section);
    moved.set(kind, left);
  }));
  moved.forEach((rows, kind) => {
    const [{ section, album_key: album }] = rows;
    const key = `${section}:${kind}`;
    if (!(editsQueue.sections[section] || []).some((group) => group.kind === kind)) {
      // The section's first change of this kind: its numbers follow with the counts.
      editsQueue.sections[section] = [...(editsQueue.sections[section] || []), { kind, albums: 0, rows: 0 }];
      editsQueue.pages[key] = { rows: [], nextAfter: null };
    }
    const page = editsQueue.pages[key];
    if (!page) return;
    const own = page.rows.filter((row) => row.album_key === album);
    const at = page.rows.findIndex((row) => row.album_key === (own.length ? album : place?.kind === kind ? place.before : null));
    const others = page.rows.filter((row) => row.album_key !== album);
    const together = [...own, ...rows].sort((row, other) => (editsQueueRowComesFirst(row, other) ? -1 : 1));
    page.rows = at < 0 ? [...others, ...together] : [...others.slice(0, at), ...together, ...others.slice(at)];
  });
  if (moved.size) mergeEditsQueueKinds();
}

// The loaded rows as `change` returns each (none: it left the queue), every page and the selection of the others kept.
async function changeEditsQueueRows(change, release = () => {}, place = null, decided = []) {
  Object.values(editsQueue.pages).forEach((page) => { page.rows = page.rows.flatMap(change); });
  renameEditsQueueRows(decided);
  moveEditsQueueRowsBetweenSections(place);
  // A read of the queue on its way may have started before this change.
  if (editsQueue.loading) editsQueue.outdated = true;
  release();
  // The changed rows show it at once; the counts follow.
  if (editsQueueDrawnTables() && state.utility.activeTab === 'edits-queue') renderUtilityEditsQueue();
  const shape = editsQueueListedShape();
  editsQueue.countsAsked += 1;
  const asked = editsQueue.countsAsked;
  try {
    // Counts only: every listed kind's first page is already here.
    const counts = await readEditsQueueJson(editsQueueSectionUrl([...new Set(EDITS_QUEUE_SECTIONS
      .flatMap((section) => (editsQueue.sections[section] || []).map((group) => group.kind)))]));
    // Those of a later decision, or of the whole queue read again, take their place.
    if (asked !== editsQueue.countsAsked) return;
    applyEditsQueueSections(counts);
    applyEditsQueueUnsavedKind();
  } catch (error) {
    showToast(editsQueueFailureText(error, 'Unable to load the Edits Queue.'), 'error', 3200);
  }
  if (state.utility.activeTab !== 'edits-queue') return;
  // The counts brought no kind and no row that is new or gone: the lists stand as the first drawing left them.
  const tables = editsQueueDrawnTables();
  if (tables && shape === editsQueueListedShape() && !editsQueueVirtualList().barHeld?.(tables)) updateEditsQueueCounts(tables);
  else renderUtilityEditsQueue();
}

// A split is decided in its own dialog, the files it makes listed: Approve (the next Write to files cuts the file), or
// on an approved split Unapprove (it is a suggestion again). Cancel leaves the row as it was.
// How a split makes its new files, as its dialog says: an MP3 cut as it is, or a converted file in the library's
// "Convert rare lossless formats to" choice.
const EDITS_QUEUE_SPLIT_FORMATS = {
  copy: 'without re-encoding',
  flac: 'as FLAC files, without quality loss',
  // DSD has no PCM form to keep exactly: its FLAC parts are 24-bit PCM.
  dsd: 'as 24-bit FLAC files',
  mp3: 'as MP3 files (320 kbps), with some quality loss',
};

// The rows an album's Split dialog decides: the row alone, or of an album held as several files (each row's track
// number its file's part) the same kind of row of each listed file, in file order.
function editsQueueSplitRows(row) {
  if (!(Number(row.track_number) > 0)) return [row];
  return editsQueueListedRows().filter((other) => other.kind === row.kind && other.album_key === row.album_key
    && other.section === row.section && Number(other.track_number) > 0)
    .sort((left, right) => Number(left.track_number) - Number(right.track_number));
}

async function confirmEditsQueueSplit(row) {
  const rows = editsQueueSplitRows(row);
  let plans;
  try {
    // One read per file, each of that file alone: an album holds a few.
    plans = await Promise.all(rows.map((file) => {
      const part = Number(file.track_number) > 0 ? `&part=${Number(file.track_number)}` : '';
      return readEditsQueueJson(`/api/musicbrainz/corrections/split-plan?album_key=${encodeURIComponent(file.album_key)}${part}`);
    }));
    // A file named with its folder when its row shows it so: another file of the album has its name.
    plans = plans.map((plan, index) => {
      const shown = String(rows[index].current_value || '');
      return shown.endsWith(`/${plan.file_name}`) ? { ...plan, file_name: shown } : plan;
    });
  } catch (error) {
    showToast(editsQueueFailureText(error, 'The split could not be read.'), 'error', 3200);
    return;
  }
  const length = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  const [plan] = plans;
  // A file the app does not cut stays whole: its CUE sheet plays it as the release's tracks.
  const part = plan.cue ? 'Track' : 'New file';
  // Where each song starts in the file (CUE frames, 75 a second), as its sheet or split places it; a cut where no
  // gap was found is marked. None placed yet: no starts.
  const start = (part) => (Number.isInteger(part.start)
    ? escapeHtml(length(Math.floor(part.start / 75)))
      + (part.note === 'best_guess' ? ` ${buildStatusBadgeHtml({ label: 'Best guess', size: 'small' })}` : '')
    : '');
  const several = plans.length > 1;
  let number = 0;
  // Several files: one table each, under its file name; the release's tracks numbered on across them.
  const table = plans.map((file, index) => buildCompactDataTable({
    id: several ? `edits-queue-split-files-${index + 1}` : 'edits-queue-split-files',
    ariaLabel: several ? file.file_name : (plan.cue ? 'Tracks' : 'New files'),
    columns: '40px minmax(0,1fr) max-content 70px',
    columnsConfig: [{ key: 'number', label: '#' }, { key: 'file', label: part }, { key: 'start', label: 'Start' },
      { key: 'length', label: 'Length' }],
    // On a phone the columns narrow so the names wrap within the dialog instead of scrolling it sideways.
    headers: 'visible', density: 'compact', overflow: 'local', frame: 'none', mobile: 'grouped',
    mobileColumns: '28px minmax(0,1fr) max-content 44px',
    rows: [...(several ? [{ key: 'file', ariaLabel: file.file_name, fullSpanContent: escapeHtml(file.file_name) }] : []),
      ...file.parts.map((part) => {
        number += 1;
        return { key: String(number), cells: { number: escapeHtml(String(number)), file: escapeHtml(part.name),
          start: start(part), length: escapeHtml(length(Number(part.length_seconds) || 0)) } };
      })] })).join('');
  const approved = row.state === 'approved';
  const count = plans.reduce((total, file) => total + file.parts.length, 0);
  const names = several ? `${plans.slice(0, -1).map((file) => file.file_name).join(', ')} and ${plans.at(-1).file_name}`
    : plan.file_name;
  const description = plan.cue
    ? `${names} ${several ? 'stay' : 'stays'} as ${several ? 'they are' : 'it is'}. `
      + `${several ? 'CUE sheets written beside them play them' : 'A CUE sheet written beside it plays it'} `
      + `as the release's ${count} tracks, each with its track's title.`
    : `${names} ${several ? 'are' : 'is'} cut into the release's ${count} tracks `
      + `${EDITS_QUEUE_SPLIT_FORMATS[plan.dsd && plan.format === 'flac' ? 'dsd' : plan.format]
        || EDITS_QUEUE_SPLIT_FORMATS.copy}. Each new file `
      + `gets its track's tags. ${several ? 'Each original file is' : 'The original file is'} removed only after `
      + 'every new file is written and checked.';
  const decided = await showAppFormDialog({ title: `Split into ${count} ${plan.cue ? 'tracks' : 'files'}?`,
    submitLabel: approved ? 'Unapprove' : 'Approve', submitVariant: approved ? 'tonal' : 'primary', buttonSize: 'small',
    description, contentHtml: table });
  if (!decided) return;
  // An approval keeps the format this dialog named (a converted file's FLAC or MP3), not whatever the setting is
  // later; each file's approval keeps its own file's plan, so each file is decided on its own.
  for (const file of rows) {
    await decideEditsQueueRows(approved ? 'unapprove' : 'approve', file.members || [file],
      { splitFormat: !approved && ['flac', 'mp3'].includes(plan.format) ? plan.format : null });
  }
}

// How a conversion makes its new files, as its dialog says: in the library's "Convert rare lossless formats to"
// choice. DSD has no PCM form to keep exactly: its FLAC files are 24-bit PCM.
const EDITS_QUEUE_CONVERT_FORMATS = {
  flac: ['FLAC files, without quality loss', 'a FLAC file, without quality loss'],
  dsd: ['24-bit FLAC files', 'a 24-bit FLAC file'],
  mp3: ['MP3 files (320 kbps), with some quality loss', 'an MP3 file (320 kbps), with some quality loss'],
};

// A conversion is decided in its own dialog, each file listed with its new file: Approve (the next Write to files
// converts them), or on an approved conversion Unapprove (it is a suggestion again). Cancel leaves the row as it was.
async function confirmEditsQueueConversion(row) {
  let plan;
  try {
    plan = await readEditsQueueJson(`/api/musicbrainz/corrections/convert-plan?album_key=${encodeURIComponent(row.album_key)}`);
    if (!Array.isArray(plan?.files) || !plan.files.length) throw new Error('This album has no file to convert.');
  } catch (error) {
    showToast(editsQueueFailureText(error, 'The conversion could not be read.'), 'error', 3200);
    return;
  }
  const length = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  const table = buildCompactDataTable({
    id: 'edits-queue-convert-files', ariaLabel: 'Files',
    columns: '40px minmax(0,1fr) minmax(0,1fr) 70px',
    columnsConfig: [{ key: 'number', label: '#' }, { key: 'file', label: 'File' }, { key: 'made', label: 'New file' },
      { key: 'length', label: 'Length' }],
    // On a phone the columns narrow so the names wrap within the dialog instead of scrolling it sideways.
    headers: 'visible', density: 'compact', overflow: 'local', frame: 'none', mobile: 'grouped',
    mobileColumns: '28px minmax(0,1fr) minmax(0,1fr) 44px',
    rows: plan.files.map((file, index) => ({ key: String(index + 1), cells: { number: escapeHtml(String(index + 1)),
      file: escapeHtml(file.name), made: escapeHtml(file.new_name),
      length: escapeHtml(length(Number(file.length_seconds) || 0)) } })) });
  const approved = row.state === 'approved';
  const count = plan.files.length;
  const one = count === 1;
  const made = EDITS_QUEUE_CONVERT_FORMATS[plan.dsd && plan.format === 'flac' ? 'dsd' : plan.format]
    || EDITS_QUEUE_CONVERT_FORMATS.flac;
  const description = one
    ? `1 ${plan.formats} file is converted to ${made[1]}. The new file keeps its track's tags and cover. `
      + 'The original file is removed only after the new file is written and checked.'
    : `${count} ${plan.formats} files are converted to ${made[0]}. Each new file keeps its track's tags and cover. `
      + 'Each original file is removed only after every new file is written and checked.';
  const decided = await showAppFormDialog({
    title: `Convert ${count} ${one ? 'file' : 'files'} to ${editsQueueConvertedFormat(plan.format)}?`,
    submitLabel: approved ? 'Unapprove' : 'Approve', submitVariant: approved ? 'tonal' : 'primary', buttonSize: 'small',
    description, contentHtml: table });
  if (!decided) return;
  // An approval keeps the format this dialog named, not whatever the setting is later.
  await decideEditsQueueRows(approved ? 'unapprove' : 'approve', row.members || [row],
    { splitFormat: !approved && ['flac', 'mp3'].includes(plan.format) ? plan.format : null });
}

// Undo of a CUE sheet the app wrote: the sheet is removed while it is as written, and the album is one file again.
async function undoEditsQueueWrittenCue(row) {
  const release = holdEditsQueueRows(row.members || [row]);
  const undone = await sendEditsQueueChange('/api/musicbrainz/corrections/written-cue/undo', { method: 'POST',
    // The sheet of the file the row shows (its change), whatever place that file has in the album's runs now.
    body: JSON.stringify({ album_key: row.album_key, part: Number(row.track_number) || 0, file: row.current_value }) },
    'The CUE sheet could not be removed.', '');
  if (undone) await readEditsQueueAgain();
  release();
  refreshEditsQueueButtons();
}

// Tags that leave their album and their song's number as they are: such a row stands where it stood once its write is
// undone. Any other gives its album another key, or its songs other places.
const EDITS_QUEUE_PLACED_TAGS = new Set(['title', 'artist', 'disc_subtitle', 'disc_total']);

// The written `rows` once their write is undone: the change itself again, waiting (`held`: the app still shows
// it) or undone. Each keeps its place, also where the filter no longer lists its state, until the queue is read again.
function showEditsQueueWritesUndone(rows, held, release, place) {
  const ids = new Set(rows.map((row) => row.id));
  const undone = (row) => editsQueueUndoneWrite(row, held);
  return changeEditsQueueRows((row) => {
    if (!ids.has(row.id)) return [row];
    const back = undone(row);
    return [{ ...back, id: editsQueueRowId(back) }];
  }, release, place, rows.map(undone));
}

// A written row once its write is undone: waiting again (`held`: the file alone has its old value back) or undone.
function editsQueueUndoneWrite(row, held) {
  const { undo_ref: _write, ...change } = editsQueueDecidedRow(row, held ? 'undo-write' : 'undo');
  return { ...change, ...(held ? { section: 'review' } : {}) };
}

// Undo, or Undo write (`held`), of written tags: each album's write puts back the picked changes' old values in the
// files, asking first where one was changed again since, as Log History's Undo of the whole write does.
async function undoEditsQueueWrites(written, held) {
  const rows = written.flatMap((row) => row.members || [row]);
  const writes = new Map();
  rows.forEach((row) => writes.set(row.undo_ref, [...(writes.get(row.undo_ref) || []), row]));
  const release = holdEditsQueueRows(rows);
  // Read beside the undo, so the row waits for no second answer. One that fails: the queue is read again.
  const placed = held ? readEditsQueueDecidedPlace(rows.map((row) => editsQueueUndoneWrite(row, held)), rows).catch(() => null) : false;
  const undone = [];
  for (const [ref, own] of writes) {
    for (let start = 0; start < own.length; start += EDITS_QUEUE_PICK_LIMIT) {
      const page = own.slice(start, start + EDITS_QUEUE_PICK_LIMIT);
      const picked = page.map((row) => Object.fromEntries(EDITS_QUEUE_ROW_KEYS.map((key) => [key, row[key]])));
      let confirm = {};
      // An answer given to values that changed since is asked again, with what they are now.
      for (let asked = 0; asked < 3; asked += 1) {
        const answer = await sendEditsQueueChange('/api/musicbrainz/corrections/history/undo', { method: 'POST',
          body: JSON.stringify({ undo_ref: ref, rows: picked, ...(held ? { held } : {}), ...confirm }) },
          'The tags could not be put back.', '');
        if (!answer?.ask) {
          if (answer?.undone === true) undone.push(...page);
          break;
        }
        if (!(await askHistoryUndo(ref, answer.ask.questions))) break;
        confirm = { confirm: answer.ask.token };
      }
    }
    // Its Log History entry is assessed again: it may be undone now.
    delete historyUndoStates()[ref];
  }
  const place = await placed;
  if (undone.length) {
    const ids = new Set(undone.map((row) => row.id));
    ids.forEach((id) => editsQueue.selected.delete(id));
    const listed = new Set(editsQueueListedRows().map((row) => row.id));
    const stands = (row) => EDITS_QUEUE_PLACED_TAGS.has(row.field) && !row.artists_joined
      // The same change suggested again beside it: both are one row now.
      && !listed.has(editsQueueRowId({ ...row, undo_ref: undefined }));
    if (place !== null && undone.every(stands) && !editsQueueRegroups(undone, ids)) {
      await showEditsQueueWritesUndone(undone, held, release, place);
    } else {
      await readEditsQueueAgain();
    }
  }
  release();
  refreshEditsQueueButtons();
}

// The top pair: the selection, or all of the page. Approve on a fully approved scope clears the approvals.
async function decideEditsQueueTop(action) {
  // A finished split or conversion can be selected with other rows, but nothing decides it again.
  const selected = editsQueueSelectedRows();
  const written = action === 'approve' ? [] : selected.filter((row) => row.undo_ref);
  if (written.length) await undoEditsQueueWrites(written, action === 'undo-write');
  if (action === 'undo-write') return undefined;
  const chosen = selected.filter((row) => row.state !== 'finished' && !row.undo_ref);
  const unread = editsQueueSelectedRests().filter((rest) => rest.changes);
  if (selected.length && !chosen.length && !unread.length) return Promise.resolve();
  // Only changes waiting for approval are approved: a selection of none never stands for all of the page.
  const decidable = (row) => action !== 'approve' || editsQueueApprovable(row);
  const picked = chosen.filter(decidable), rests = unread.filter(decidable);
  if (chosen.length + unread.length && !picked.length && !rests.length) return Promise.resolve();
  const approved = !rests.length && (picked.length ? picked.every((row) => row.state === 'approved') : editsQueueAllApproved());
  const decided = action === 'approve' && approved ? 'unapprove' : action;
  return decideEditsQueueRows(decided, picked.length || rests.length ? picked : null, { rests });
}

// Clear applied: the applied, written and undone changes leave the queue (nothing is deleted).
async function clearEditsQueueApplied() {
  await sendEditsQueueChange('/api/musicbrainz/corrections/clear-applied', { method: 'POST' },
    'The applied changes could not be cleared.', 'queue');
  await loadUtilityEditsQueue(true);
}

// Edit Tags' footer note: Edits Queue opened on Data Correction.
function openEditsQueueDataCorrection() {
  editsQueue.tab = 'data-correction';
  setUtilityActiveTab('edits-queue');
  openUtilityModal({ resetSearch: true, resetSelection: false, forceLoad: true });
}

// Go to Edits Queue (a Problematic Files change): the queue opens at the change's row, named by its album and change
// as an Approve names it (EDITS_QUEUE_ROW_KEYS), with its kind. That kind, and the whole albums sent to review, read
// on a page at a time as scrolling would, only until the page holding the album: the server says when a page
// reaches it, so a change no longer queued stops there too. The row then comes into view and blinks twice, as a
// cleared search's track does in Loose Tracks.
const EDITS_QUEUE_WHOLE_ALBUMS = 'whole_album';

function openEditsQueueRow(key) {
  const row = Object.fromEntries(EDITS_QUEUE_ROW_KEYS.map((name) => [name, key[name]]));
  row.disc_number = Number(row.disc_number);
  row.track_number = Number(row.track_number);
  const kinds = [...new Set([key.kind, EDITS_QUEUE_WHOLE_ALBUMS])];
  kinds.forEach((kind) => editsQueue.collapsed.delete(kind));
  // The row is opened in the whole queue: a search or a filter would hide it.
  if (editsQueueNarrowed()) {
    editsQueue.filter = { states: [], kinds: [] };
    editsQueue.kinds = null;
    editsQueue.query = '';
    const input = editsQueue.searchBox?.querySelector?.('input[type="search"]');
    if (input) {
      input.value = '';
      if (typeof updateSearchClearAction === 'function') updateSearchClearAction(input);
    }
  }
  editsQueue.found = null;
  editsQueue.target = { id: editsQueueRowId(row), album_key: row.album_key, kinds };
  openEditsQueueDataCorrection();
}

// The target's shown row (one change of several tracks is one row) and the kind listing it.
function editsQueueTargetShown(target) {
  if (editsQueueReadsFlat()) {
    const row = editsQueueShownListedRows().find((entry) => entry.members.some((member) => member.id === target.id));
    return row ? { row, kind: 'flat' } : null;
  }
  for (const kind of target.kinds) {
    const group = editsQueueGroup(kind);
    const row = group && editsQueueShownRows(editsQueueKindRows(group))
      .find((entry) => entry.members.some((member) => member.id === target.id));
    if (row) return { row, kind };
  }
  return null;
}

async function findEditsQueueTarget() {
  const target = editsQueue.target;
  const pending = (section, kind) => {
    const page = editsQueue.pages[`${section}:${kind}`];
    return page && page.nextAfter !== null && page.reached !== target.album_key ? page : null;
  };
  if (editsQueueReadsFlat()) {
    await editsQueue.pageReads.get(EDITS_QUEUE_FLAT_PAGE);
    for (let page = editsQueueFlatPage(); page && page.nextAfter !== null && page.reached !== target.album_key
      && editsQueue.target === target && !editsQueueTargetShown(target); page = editsQueueFlatPage()) {
      await loadEditsQueueFlatMore({ through: target.album_key });
      // The read failed, or the queue was read again meanwhile.
      if (editsQueueFlatPage() === page) break;
    }
  } else for (const kind of target.kinds) {
    for (const section of (editsQueueGroup(kind)?.sections || []).filter((name) => EDITS_QUEUE_SECTIONS.includes(name))) {
      // A kind below the first screen has no page yet: its first one is read through the album too.
      await loadEditsQueueKindPage(section, kind, { through: target.album_key });
      for (let page = pending(section, kind); page && editsQueue.target === target && !editsQueueTargetShown(target);
        page = pending(section, kind)) {
        await loadEditsQueueKindPage(section, kind, { more: true, through: target.album_key });
        // The read failed, or the queue was read again meanwhile.
        if (editsQueue.pages[`${section}:${kind}`] === page) break;
      }
    }
  }
  if (editsQueue.target !== target) return;
  editsQueue.target = null;
  const shown = editsQueueTargetShown(target);
  if (!shown) return;
  editsQueue.found = { id: shown.row.id, until: Date.now() + ALBUM_TRACK_TABLE_FOUND_FLASH_MS };
  editsQueue.lists.get(editsQueue.view === 'flat' ? 'flat' : shown.kind)?.reveal(shown.row.id);
  flashEditsQueueFoundRow();
}

// The found row stays in view and blinking through the queue's redraws while its flash lasts.
function flashEditsQueueFoundRow() {
  const found = editsQueue.found;
  if (!found) return;
  const row = getUtilityModalElements().detail?.querySelector?.(`[data-edits-queue-row="${cssEscape(found.id)}"]`) || null;
  const flashing = flashAlbumTrackTableFoundRow(row, found.until, () => {
    if (editsQueue.found === found) editsQueue.found = null;
  });
  if (!flashing) editsQueue.found = null;
}

function handleMusicBrainzCorrectionEvent(event) {
  const target = event.target;
  if (!target?.closest?.('.edits-queue')) return false;
  const control = (selector) => target.closest(selector);
  const actions = [
    ...EDITS_QUEUE_FILTER_ACTIONS,
    ['#edits-queue-auto-submit', (node) => { if (!node.disabled) void setEditsQueueAutoSubmit(node.getAttribute('aria-checked') !== 'true'); }],
    ['[data-edits-queue-view]', (node) => { editsQueue.view = node.getAttribute('data-edits-queue-view') === 'flat' ? 'flat' : 'grouped'; editsQueue.onlySelected = false; if (editsQueue.kinds) mergeEditsQueueKinds(); renderUtilityEditsQueue(); }],
    ['[data-edits-queue-write]', (node) => { if (!node.disabled) void startEditsQueueWrite(); }],
    ['[data-edits-queue-top-action]', (node) => { if (!node.disabled) void decideEditsQueueTop(node.getAttribute('data-edits-queue-top-action')); }],
    ['[data-edits-queue-read-again]', (node) => { void readEditsQueueUnreadable(node.getAttribute('data-edits-queue-read-again')); }],
    ['[data-edits-queue-clear-selection]', () => editsQueue.selection?.clear()],
    ['[data-edits-queue-clear-applied]', (node) => { if (!node.disabled) void clearEditsQueueApplied(); }],
    ['[data-edits-queue-move] [data-path-input-browse]', (node) => { if (!node.disabled) void chooseEditsQueueMoveFolder(node); }],
    ['[data-edits-queue-row-action]', (node) => {
      const row = editsQueueShownListedRows().find((entry) => entry.id === node.getAttribute('data-edits-queue-row-id'));
      const action = node.getAttribute('data-edits-queue-row-action');
      if (!row || node.disabled) return;
      if (row.undo_ref) void undoEditsQueueWrites([row], action === 'undo-write');
      else if (action === 'undo' && row.state === 'written') void undoEditsQueueWrittenCue(row);
      else if (action === 'approve' && isOneFileRow(row)) void confirmEditsQueueSplit(row);
      else if (action === 'approve' && row.kind === EDITS_QUEUE_CONVERT_KIND) void confirmEditsQueueConversion(row);
      else void decideEditsQueueRows(action === 'approve' && row.state === 'approved' ? 'unapprove' : action, row.members);
    }],
  ];
  for (const [selector, run] of actions) {
    const node = control(selector);
    if (node) {
      event.preventDefault();
      run(node);
      return true;
    }
  }
  return false;
}
