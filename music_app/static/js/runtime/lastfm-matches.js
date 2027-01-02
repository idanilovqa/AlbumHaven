/* Last.fm matches: three entries of the Problematic Files list. "Last.fm" lists the names played there that have no
   sure song in the library and lets the listener choose one; "Played, but not in your library" lists the albums the
   library lacks; "No public count" lists the library's songs that Last.fm gave no plays for, by reason. The lists are read page by page, a section's first page once it is open and on screen, and only the
   rows near the screen are mounted. The songs a name may be open in a FloatingWindow, or in the row on a phone. */
const LASTFM_MATCHES_ENTRY = { key: 'lastfm:matches', entity_kind: 'lastfm_matches' };
const LASTFM_ALBUMS_ENTRY = { key: 'lastfm:missing-albums', entity_kind: 'lastfm_matches' };
const LASTFM_NO_COUNT_ENTRY = { key: 'lastfm:no-count', entity_kind: 'lastfm_matches' };
const LASTFM_SECTIONS = [
  ['need', 'Needs a match'],
  ['version', 'Versions missing from your library'],
  ['split', 'Several recordings'],
  ['none', 'Not in library'],
  ['yours', 'Chosen by you'],
];
const LASTFM_NO_COUNT_SECTIONS = [
  ['unknown', 'Unknown artist'],
  ['various', 'Credited to Various'],
  ['untitled', 'No real title'],
  ['unheard', 'On Last.fm with 0 plays'],
  ['missing', 'Not found on Last.fm'],
];
const LASTFM_REASONS = {
  similar_title: 'Similar title',
  wrong_album: 'Not on the album Last.fm names',
  same_title: 'Same title, may be another song',
  related_artist: 'By a related artist',
  several_recordings: 'Several recordings',
  other_version: 'Version missing from your library',
  artist_not_in_library: 'Artist not in your library',
  song_not_in_library: 'Song not in your library',
};
const LASTFM_SONG_LABELS = {
  different_edit: 'Different edit',
  not_live: 'Not live',
  different_length: 'Different length',
  another_artist: 'Another artist',
};
const LASTFM_TYPING_MS = 250;
const LASTFM_MARK_HTML = '<span class="lastfm-mark" aria-hidden="true"><svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor"><path d="M10.584 17.21l-.88-2.392s-1.43 1.594-3.573 1.594c-1.897 0-3.244-1.649-3.244-4.288 0-3.382 1.704-4.591 3.381-4.591 2.42 0 3.189 1.567 3.849 3.574l.88 2.749c.88 2.666 2.529 4.81 7.285 4.81 3.409 0 5.718-1.044 5.718-3.793 0-2.227-1.265-3.381-3.63-3.931l-1.758-.385c-1.21-.275-1.567-.77-1.567-1.595 0-.934.742-1.484 1.952-1.484 1.32 0 2.034.495 2.144 1.677l2.749-.33c-.22-2.474-1.924-3.492-4.729-3.492-2.474 0-4.893.935-4.893 3.932 0 1.87.907 3.051 3.189 3.601l1.87.44c1.402.33 1.869.907 1.869 1.704 0 1.017-.99 1.43-2.86 1.43-2.776 0-3.93-1.457-4.59-3.464l-.907-2.75c-1.155-3.573-2.997-4.893-6.653-4.893C2.144 5.333 0 7.89 0 12.233c0 4.18 2.144 6.434 5.993 6.434 3.106 0 4.591-1.457 4.591-1.457z"/></svg></span>';

// summary: the numbers last read; reading: their read of this opening of Settings; view: the detail on screen;
// finder: the name whose songs are open; saving: the names whose choice is on its way to the server.
const lastfmMatches = { summary: null, failed: false, entries: [], reading: null, view: null, finder: null, saving: new Set() };

const lastfmNumber = (value) => Number(value || 0).toLocaleString('en-US');
const lastfmCount = (value, one, many) => `${lastfmNumber(value)} ${Number(value) === 1 ? one : many}`;

async function requestLastfmMatches(path, { method = 'GET', body } = {}) {
  const unreachable = 'Album Haven could not reach the Last.fm matches. Try again.';
  const response = await fetch(`/utilities/lastfm/${path}`, {
    method,
    headers: { Accept: 'application/json', ...(body ? { 'Content-Type': 'application/json' } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  }).catch((error) => { throw new Error(unreachable, { cause: error }); });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(data?.error || unreachable);
  return data;
}

function showLastfmFailure(error) {
  console.warn('[AlbumHaven][Last.fm matches]', error);
  showToast(String(error?.message || error), 'error', 4800);
}

// ---- The entries of the Problematic Files list ----

function isLastfmMatchesKey(key) {
  return key === LASTFM_MATCHES_ENTRY.key || key === LASTFM_ALBUMS_ENTRY.key || key === LASTFM_NO_COUNT_ENTRY.key;
}

function setLastfmSummary(summary) {
  lastfmMatches.summary = summary;
  // The library's songs without a count need no import of anyone's plays.
  lastfmMatches.entries = [...(summary?.available ? [LASTFM_MATCHES_ENTRY] : []),
    ...(summary?.available && summary.missing_albums ? [LASTFM_ALBUMS_ENTRY] : []),
    ...(lastfmNoCountTotal(summary) ? [LASTFM_NO_COUNT_ENTRY] : [])];
}

// Every section of the entry but the names the account already chose a song for.
const lastfmUnmatchedTotal = (summary) => ['need', 'version', 'split', 'none'].reduce((total, key) => total + (summary?.sections?.[key] || 0), 0);
const lastfmNoCountTotal = (summary) => Object.values(summary?.no_count || {}).reduce((total, songs) => total + songs, 0);
const lastfmSectionsOf = (key) => (key === LASTFM_NO_COUNT_ENTRY.key ? LASTFM_NO_COUNT_SECTIONS : LASTFM_SECTIONS);
const isLastfmNoCountSection = (section) => LASTFM_NO_COUNT_SECTIONS.some(([key]) => key === section);

// Read once for each opening of Settings; the entries of the opening before stand until it answers.
function loadLastfmMatchesSummary() {
  lastfmMatches.reading ||= (async () => {
    try {
      setLastfmSummary(await requestLastfmMatches('matches/summary'));
      lastfmMatches.failed = false;
    } catch (error) {
      // The other problems do not depend on it: the entries stay out and nothing covers the list.
      console.warn('[AlbumHaven][Last.fm matches]', error);
      lastfmMatches.failed = true;
    }
    showLastfmNumbers();
    if (state.utility.activeTab === 'problematic-files' && isUtilityModalOpen()) renderProblematicFilesTab({ preserveProblematicTree: true });
  })();
  return lastfmMatches.reading;
}

// The entries the list shows. They have no problem type, and a search finds them by their own words.
function getLastfmMatchEntries() {
  if (!lastfmMatches.entries.length || (state.utility.selectedProblemFilters || []).length) return [];
  const query = String(state.utility.searchQuery || '').trim().toLowerCase();
  return query ? lastfmMatches.entries.filter((entry) => {
    const { label, subtitle } = getLastfmEntryNavigationOptions(entry, false);
    return `${label} ${subtitle}`.toLowerCase().includes(query);
  }) : lastfmMatches.entries;
}

// The list as it is shown, entries first; the same array for the same list, so a render copies nothing again.
const lastfmListedProblems = new WeakMap();
function withLastfmMatchEntries(items, entries) {
  if (!entries.length) return items;
  let listed = lastfmListedProblems.get(items);
  if (listed?.entries !== entries || listed.length !== items.length) {
    listed = { entries, length: items.length, items: [...entries, ...items] };
    lastfmListedProblems.set(items, listed);
  }
  return listed.items;
}

function getLastfmEntryNavigationOptions(entry, selected) {
  const summary = lastfmMatches.summary;
  const [label, subtitle] = {
    [LASTFM_MATCHES_ENTRY.key]: ['Last.fm', `${lastfmCount(lastfmUnmatchedTotal(summary), 'song', 'songs')} not matched`],
    [LASTFM_ALBUMS_ENTRY.key]: ['Played, but not in your library', lastfmCount(summary?.missing_albums, 'album', 'albums')],
    [LASTFM_NO_COUNT_ENTRY.key]: ['No public count', lastfmCount(lastfmNoCountTotal(summary), 'song', 'songs')],
  }[entry.key];
  return {
    variant: 'wide', action: true, key: entry.key, selected, label, title: label, subtitle,
    artworkHtml: LASTFM_MARK_HTML, attributes: { 'data-problematic-album-key': entry.key },
  };
}

// After a choice: the numbers of the entries, the sections and the sentence above them.
function showLastfmNumbers() {
  const { summary, entries, view } = lastfmMatches;
  if (!summary) return;
  const list = getUtilityModalElements().list;
  for (const entry of entries) {
    const row = list?.querySelector?.(`[data-problematic-album-key="${entry.key}"]`);
    if (row) window.NavigationTree.updateItem(row, { ...getLastfmEntryNavigationOptions(entry, false), artworkHtml: undefined });
  }
  if (view?.key !== LASTFM_MATCHES_ENTRY.key) return;
  view.root.querySelector('.utility-rule-description').textContent = lastfmPlacedText(summary);
  for (const [key, title] of LASTFM_SECTIONS) {
    view.root.querySelector(`[data-utility-section-toggle="lastfm:${key}"] .utility-detail-section-title`).textContent = lastfmSectionTitle(key, title);
  }
}

const lastfmPlacedText = (summary) => `${lastfmNumber(summary.placed)} of your ${lastfmNumber(summary.plays)} plays have a song in your library.${summary.can_choose ? ' Match the others here.' : ''}`;
const lastfmSectionTitle = (key, title) => `${title} (${lastfmNumber({ ...lastfmMatches.summary?.sections, ...lastfmMatches.summary?.no_count }[key])})`;

// ---- The detail: its lists ----

function newLastfmPage() {
  return { items: [], next: null, total: 0, loaded: false, loading: false, failed: false };
}

function renderLastfmMatchesDetail(detail, key) {
  const { summary, view: shown } = lastfmMatches;
  const mobile = usesMobilePageLayout();
  if (shown?.key === key && shown.mobile === mobile && shown.root.isConnected) return;
  disposeLastfmMatchesView();
  if (!summary) {
    detail.innerHTML = lastfmMatches.failed
      ? buildOnPageAlertHtml({ severity: 'error', title: 'Last.fm matches unavailable', message: 'Album Haven could not read them. Open Problematic Files again to retry.' })
      : '<div class="utility-empty-state">Loading Last.fm matches…</div>';
    return;
  }
  const albums = key === LASTFM_ALBUMS_ENTRY.key;
  const noCount = key === LASTFM_NO_COUNT_ENTRY.key;
  const sections = lastfmSectionsOf(key);
  const keys = albums ? ['albums'] : sections.map(([section]) => section);
  const slot = (section) => `<div class="lastfm-list" data-lastfm-list="${section}">${lastfmLoadingHtml(section)}</div>`;
  if (!albums) {
    const collapsed = state.utility.collapsedSections;
    keys.forEach((section, index) => { collapsed[`lastfm:${section}`] ??= index > 0; });
  }
  detail.innerHTML = `<div class="lastfm-matches" data-lastfm-view="${key}">
    <h3 class="utility-detail-title">${getLastfmEntryNavigationOptions({ key }, false).label}</h3>
    <p class="utility-rule-description">${albums
    ? 'You played these albums on Last.fm, but your library does not have them. Songs you have in another version are counted there. When you add the album, its plays move to it.'
    : noCount ? 'Last.fm gave no number of plays for these songs of your library. A song leaves this list once its count is found.'
      : lastfmPlacedText(summary)}</p>
    <div class="utility-rule-detail lastfm-filter">${searchInputHtml('lastfm-filter', albums ? 'Filter these albums' : 'Filter these songs')}</div>
    ${albums ? slot('albums') : sections.map(([section, title]) => buildUtilityCollapsibleSection(`lastfm:${section}`, lastfmSectionTitle(section, title), slot(section))).join('')}
  </div>`;
  const view = {
    key, mobile, root: detail.firstElementChild, canChoose: summary.can_choose === true, query: '', timer: 0,
    pages: new Map(keys.map((section) => [section, newLastfmPage()])), lists: new Map(), onScreen: new Set(), observer: null,
  };
  lastfmMatches.view = view;
  view.observer = new IntersectionObserver((changes) => {
    for (const { target, isIntersecting } of changes) {
      const section = target.getAttribute('data-lastfm-list');
      if (!isIntersecting) { view.onScreen.delete(section); continue; }
      view.onScreen.add(section);
      const page = view.pages.get(section);
      if (!page.loaded && !page.failed) void loadLastfmPage(section);
    }
  });
  view.root.querySelectorAll('[data-lastfm-list]').forEach((element) => view.observer.observe(element));
}

function lastfmLoadingHtml(section) {
  return `<p class="utility-detail-meta lastfm-empty" role="status">${section === 'albums' ? 'Loading albums…' : 'Loading songs…'}</p>`;
}

const lastfmListSlot = (view, section) => view.root.querySelector(`[data-lastfm-list="${section}"]`);

// The next page of a list; its first one when it has none yet.
async function loadLastfmPage(section) {
  const view = lastfmMatches.view;
  const page = view?.pages.get(section);
  if (!page || page.loading || (page.loaded && !page.next)) return;
  page.loading = true;
  // A list filtered anew or left has another page object: a reply for the old one changes nothing.
  const current = () => lastfmMatches.view === view && view.pages.get(section) === page;
  try {
    const query = new URLSearchParams({ q: view.query, after: page.next || '' });
    if (section !== 'albums') query.set('section', section);
    const data = await requestLastfmMatches(`${section === 'albums' ? 'missing-albums' : isLastfmNoCountSection(section) ? 'no-count' : 'matches'}?${query}`);
    if (!current()) return;
    const known = new Set(page.items.map((item) => item.id));
    page.items.push(...data.items.filter((item) => !known.has(item.id)).map((item) => ({ ...item, key: String(item.id) })));
    Object.assign(page, { next: data.next || null, total: Number(data.total) || 0, loaded: true, failed: false });
  } catch (error) {
    if (!current()) return;
    page.failed = true;
    showLastfmFailure(error);
  } finally {
    page.loading = false;
  }
  renderLastfmList(view, section);
}

function lastfmTable(view, section) {
  const phone = view.mobile;
  const base = { id: `lastfm-${section}`, headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', mobileRows: 'spaced', frame: 'outline' };
  if (section === 'albums') {
    return {
      ...base, ariaLabel: 'Albums you played that are not in your library',
      columns: phone ? '1fr 1fr' : 'minmax(200px,1fr) 64px 64px 150px',
      columnsConfig: [{ key: 'song', label: 'Album on Last.fm' }, { key: 'length', label: 'Songs' },
        ...(phone ? [] : [{ key: 'plays', label: 'Plays' }, { key: 'why', label: 'Added to songs you own' }])],
      emptyHtml: `<p class="utility-detail-meta lastfm-empty">${view.query ? 'No albums match your filter.' : 'No albums.'}</p>`,
    };
  }
  if (isLastfmNoCountSection(section)) {
    return {
      ...base, ariaLabel: LASTFM_NO_COUNT_SECTIONS.find(([key]) => key === section)[1],
      columns: phone ? '1fr' : 'minmax(200px,1fr) minmax(180px,.9fr) 64px',
      columnsConfig: [{ key: 'song', label: 'Song' }, ...(phone ? [] : [{ key: 'album', label: 'Album' }, { key: 'length', label: 'Length' }])],
      emptyHtml: `<p class="utility-detail-meta lastfm-empty">${view.query ? 'No songs match your filter.' : 'No songs.'}</p>`,
    };
  }
  const action = view.canChoose;
  return {
    ...base, ariaLabel: LASTFM_SECTIONS.find(([key]) => key === section)[1], actionTrackWidth: '44px',
    columns: `${phone ? '1fr 1fr 1fr' : 'minmax(180px,1fr) 64px 56px minmax(180px,.9fr)'}${action ? ' 44px' : ''}`,
    columnsConfig: [{ key: 'song', label: 'Played on Last.fm' }, { key: 'length', label: 'Length' },
      ...(phone ? [] : [{ key: 'plays', label: 'Plays' }]),
      { key: 'why', label: section === 'yours' ? 'Your choice' : section === 'version' ? 'Counted on' : 'Why' },
      ...(action ? [{ key: 'action', label: 'Actions', header: 'screen-reader', action: true }] : [])],
    emptyHtml: `<p class="utility-detail-meta lastfm-empty">${view.query ? 'No songs match your filter.' : section === 'yours' ? 'Nothing chosen yet.' : 'No songs.'}</p>`,
  };
}

const lastfmChipHtml = (text) => `<span class="utility-track-problem-chip utility-rule-problem-chip">${escapeHtml(text)}</span>`;
// A name with what is to be said about it as labels beside it, and a line of facts under it.
const lastfmLineHtml = (title, meta, labels = []) => `<div class="utility-rule-album-title lastfm-labelled" title="${escapeHtml(title)}">${escapeHtml(title)}${labels.map(lastfmChipHtml).join('')}</div>`
  + `<div class="utility-rule-album-meta" title="${escapeHtml(meta)}">${escapeHtml(meta)}</div>`;
const lastfmSentText = (item) => [item.artist, item.album].filter(Boolean).join(' · ');
const lastfmSongPlace = (song) => song.album || (song.folder ? `Folder “${song.folder}”` : 'No album');
const lastfmSongLabels = (song) => (song.labels || []).map((label) => LASTFM_SONG_LABELS[label]).filter(Boolean);
const lastfmSongDisc = (song) => (song.disc ? `Disc ${song.disc}` : '');

function lastfmSongLineHtml(song, labels = []) {
  return lastfmLineHtml(song.title, [song.artist, lastfmSongPlace(song), lastfmSongDisc(song), song.year,
    formatTrackDuration(song.length)].filter(Boolean).join(' · '), labels);
}

// What became of a name: the listener's choice, the version its plays are counted on, or why it has no song.
function lastfmWhyHtml(item) {
  if (item.choice) return item.choice.song ? lastfmSongLineHtml(item.choice.song) : lastfmLineHtml('Not in my library', 'Your choice');
  if (item.counted) return lastfmSongLineHtml(item.counted, lastfmSongLabels(item.counted));
  const reason = LASTFM_REASONS[item.reason];
  return reason ? lastfmChipHtml(reason) : '';
}

function lastfmRow(view, section, item) {
  const phone = view.mobile;
  if (section === 'albums') {
    return { key: `albums:${item.id}`, cells: {
      song: lastfmLineHtml(item.album, item.artist),
      length: phone ? [lastfmCount(item.songs, 'song', 'songs'), lastfmCount(item.plays, 'play', 'plays'),
        item.counted ? `${lastfmNumber(item.counted)} added to songs you own` : ''].filter(Boolean).join(' · ') : lastfmNumber(item.songs),
      plays: lastfmNumber(item.plays),
      why: item.counted ? lastfmCount(item.counted, 'play', 'plays') : '–',
    } };
  }
  if (isLastfmNoCountSection(section)) {
    const album = lastfmLineHtml(lastfmSongPlace(item), [item.year, lastfmSongDisc(item)].filter(Boolean).join(' · '));
    return { key: `${section}:${item.id}`, cells: {
      song: phone ? lastfmLineHtml(item.title, [item.artist, lastfmSongPlace(item), formatTrackDuration(item.length)].filter(Boolean).join(' · '))
        : lastfmLineHtml(item.title, item.artist),
      album, length: formatTrackDuration(item.length) || '–',
    } };
  }
  const key = `${section}:${item.id}`;
  const label = `Find a match for ${item.title}`;
  return { key, dataAttributes: view.canChoose ? { 'lastfm-row': key } : {}, cells: {
    song: lastfmLineHtml(item.title, lastfmSentText(item)),
    length: phone ? [lastfmCount(item.plays, 'play', 'plays'), formatTrackDuration(item.length)].filter(Boolean).join(' · ')
      : formatTrackDuration(item.length) || '–',
    plays: lastfmNumber(item.plays),
    why: lastfmWhyHtml(item),
    action: view.canChoose ? window.ButtonComponent.renderActionButton({ icon: 'search', ariaLabel: label, title: label,
      attributes: { 'data-lastfm-find': key, 'aria-expanded': String(lastfmMatches.finder?.key === key) } }) : '',
  } };
}

function disposeLastfmList(view, section) {
  view.lists.get(section)?.list.dispose();
  view.lists.delete(section);
}

function renderLastfmList(view, section) {
  const page = view.pages.get(section);
  const slot = lastfmListSlot(view, section);
  if (!page.loaded) {
    if (!page.failed) return;
    disposeLastfmList(view, section);
    slot.innerHTML = `<div class="lastfm-failed" role="status"><p class="utility-detail-meta">These ${section === 'albums' ? 'albums' : 'songs'} could not be read.</p>${
      window.ButtonComponent.renderButton({ label: 'Try again', attributes: { 'data-lastfm-retry': section } })}</div>`;
    return;
  }
  if (!page.items.length) {
    disposeLastfmList(view, section);
    slot.innerHTML = buildUtilityCompactTable({ ...lastfmTable(view, section), rows: [] });
    return;
  }
  if (view.lists.get(section)?.page !== page) mountLastfmList(view, section, page);
  const { list, body, rowStride } = view.lists.get(section);
  // The rows not read yet keep their room, so the sections below never move while a page arrives.
  body.style.minHeight = page.next ? `${Math.round(page.total * rowStride)}px` : '';
  list.render(page.items, '', { footer: !page.next ? '' : page.failed ? 'The next ones could not be read. Scroll to try again.'
    : section === 'albums' ? 'Loading more albums…' : 'Loading more songs…' });
}

function mountLastfmList(view, section, page) {
  disposeLastfmList(view, section);
  const table = lastfmTable(view, section);
  const rowsHtml = (items) => buildCompactDataTableRowsHtml({ ...table, rows: items.map((item) => lastfmRow(view, section, item)) });
  const slot = lastfmListSlot(view, section);
  slot.innerHTML = buildUtilityCompactTable({ ...table, rows: [], emptyHtml: '' });
  slot.querySelector('[data-cdt-empty]')?.remove();
  const body = slot.querySelector('.compact-data-table-body');
  // Names wrap and phone rows stack, so rows differ in height: the first ones stand for those not mounted yet.
  const sample = page.items.slice(0, 10);
  body.innerHTML = rowsHtml(sample);
  const rowStride = Math.max(1, body.getBoundingClientRect().height / sample.length);
  body.replaceChildren();
  const list = window.ProblematicFilesVirtualList.create({
    list: body, rowStride, measureRows: true,
    renderRow: (item) => rowsHtml([item]),
    onRowMounted: (row, item) => {
      const { finder } = lastfmMatches;
      if (finder?.element && finder.key === `${section}:${item.id}`) row.append(finder.element);
    },
    onNearEnd: ({ scrolled }) => {
      // Only a list on screen reads on, and after a failure only once the page is scrolled.
      const shown = view.pages.get(section);
      if (view.onScreen.has(section) && shown.loaded && (!shown.failed || scrolled)) void loadLastfmPage(section);
    },
  });
  view.lists.set(section, { list, body, page, rowStride });
}

// The rows on screen stay until the filtered ones arrive; a list out of sight is read again once it is seen.
function filterLastfmLists(view, query) {
  if (lastfmMatches.view !== view || view.query === query) return;
  closeLastfmFinder();
  view.query = query;
  for (const section of view.pages.keys()) {
    view.pages.set(section, newLastfmPage());
    if (view.onScreen.has(section)) void loadLastfmPage(section);
    else {
      disposeLastfmList(view, section);
      lastfmListSlot(view, section).innerHTML = lastfmLoadingHtml(section);
    }
  }
}

function toggleLastfmSection(toggle) {
  const sectionKey = toggle.getAttribute('data-utility-section-toggle');
  const collapsed = !state.utility.collapsedSections[sectionKey];
  state.utility.collapsedSections[sectionKey] = collapsed;
  const section = toggle.closest('.utility-detail-section');
  section.classList.toggle('is-collapsed', collapsed);
  section.querySelector('.utility-section-content').hidden = collapsed;
  toggle.setAttribute('aria-expanded', String(!collapsed));
  if (!collapsed) lastfmMatches.view.lists.get(sectionKey.slice('lastfm:'.length))?.list.sync();
}

// ---- The songs a name may be ----

const lastfmFinderRoot = (finder) => finder.element || floatingWindowState.current?.element || null;

function lastfmLengthText(finder) {
  const length = finder.songs?.length ?? finder.item.length;
  return length ? `${formatTrackDuration(length)} on Last.fm` : length === 0 ? 'Last.fm has no length for this song' : '';
}

// Beside the chosen song, or "Not in my library" when that is the choice: the choice goes, and matching decides again.
const lastfmUndoHtml = (songId, choice) => window.ButtonComponent.renderButton({ label: 'Undo', size: 'small',
  hidden: !choice || (choice.song?.id ?? null) !== songId, attributes: { 'data-lastfm-undo': songId ?? 'none' } });

function lastfmFinderHtml(finder) {
  return `<p class="lastfm-sent">${finder.inRow ? '' : `${escapeHtml(lastfmSentText(finder.item))}<br>`}<strong data-lastfm-length>${lastfmLengthText(finder)}</strong></p>${
    searchInputHtml('lastfm-song-search', 'Search your library')}<div class="lastfm-offers" data-lastfm-offers>${lastfmOffersHtml(finder)}</div><div class="lastfm-finder-actions">${lastfmUndoHtml(null, finder.item.choice)}${
    window.ButtonComponent.renderButton({ label: 'Not in my library', className: 'action-button--destructive',
      attributes: { 'data-lastfm-none': '1', 'aria-pressed': String(Boolean(finder.item.choice && !finder.item.choice.song)) } })}</div>`;
}

function lastfmOffersHtml(finder) {
  const note = (text) => `<p class="utility-detail-meta" role="status">${text}</p>`;
  const { songs: found, searched } = finder;
  const heading = `<h4 class="utility-detail-section-title">${searched ? 'Found in your library' : 'Suggested songs'}</h4>`;
  if (!found) return heading + note(finder.failed ? 'The songs could not be read. Type to try again.' : 'Loading songs…');
  const chosen = finder.item.choice?.song?.id;
  const rows = found.songs.map((song) => {
    const labels = lastfmSongLabels(song);
    const facts = [song.artist, lastfmSongPlace(song), lastfmSongDisc(song)].filter(Boolean).join(' · ');
    return `<div class="lastfm-result">${window.NavigationTree.renderItem({
      variant: 'wide', action: true, key: `song-${song.id}`, selected: song.id === chosen, label: song.title,
      subtitle: facts, chips: labels, year: song.year || '', count: formatTrackDuration(song.length) || null,
      artworkHtml: buildUtilityAlbumArtbox({}, { label: lastfmSongPlace(song), source: song.cover_url || '' }),
      title: [song.title, facts, song.year, ...labels].filter(Boolean).join('\n'),
      attributes: { 'data-lastfm-song': song.id },
    })}${lastfmUndoHtml(song.id, finder.item.choice)}</div>`;
  });
  const others = found.others ? (found.others === 1 ? '1 other song found, but it is not this song.'
    : `${lastfmNumber(found.others)} other songs found, but they are not this song.`) : '';
  return heading + (rows.length ? `<div class="lastfm-results">${rows.join('')}</div>` : '')
    + (found.more ? note(`${lastfmNumber(found.more)} more. Type more words to narrow it down.`) : '')
    + (others ? note(others) : rows.length ? '' : note(searched ? 'No song found.' : 'You have no version of this song. Search for it above if you think you do.'));
}

function markLastfmFinderRow() {
  const open = lastfmMatches.finder?.key;
  lastfmMatches.view?.root.querySelectorAll('[data-lastfm-find]').forEach((button) => {
    button.setAttribute('aria-expanded', String(button.getAttribute('data-lastfm-find') === open));
  });
}

function toggleLastfmFinder(row) {
  const { view, finder: open } = lastfmMatches;
  const key = row.getAttribute('data-lastfm-row');
  if (open?.key === key) { closeLastfmFinder(); return; }
  const [section, id] = key.split(':');
  const item = view.pages.get(section)?.items.find((entry) => entry.key === id);
  if (!item) return;
  const finder = { key, item, section, inRow: view.mobile, element: null, text: '', searched: '', songs: null, failed: false, token: 0, timer: 0 };
  const button = row.querySelector('[data-lastfm-find]');
  if (view.mobile) {
    closeLastfmFinder();
    finder.element = document.createElement('div');
    finder.element.className = 'lastfm-finder';
    finder.element.setAttribute('role', 'cell');
    finder.element.setAttribute('data-cdt-row-panel', '');
    finder.element.innerHTML = lastfmFinderHtml(finder);
    lastfmMatches.finder = finder;
    row.append(finder.element);
    view.lists.get(section).list.sync();
    finder.element.scrollIntoView({ block: 'nearest' });
  } else {
    if (open) {
      window.clearTimeout(open.timer);
      updateFloatingWindow({ title: item.title, bodyHtml: lastfmFinderHtml(finder), anchor: button });
    } else {
      openFloatingWindow({
        title: item.title, bodyHtml: lastfmFinderHtml(finder), anchor: button, owner: view.root,
        onClose: () => {
          window.clearTimeout(lastfmMatches.finder?.timer);
          lastfmMatches.finder = null;
          markLastfmFinderRow();
        },
      });
    }
    lastfmMatches.finder = finder;
    const root = lastfmFinderRoot(finder);
    root.querySelector('input').focus({ preventScroll: true });
  }
  markLastfmFinderRow();
  void loadLastfmSongs(finder);
}

function closeLastfmFinder({ restoreFocus = false } = {}) {
  const { finder, view } = lastfmMatches;
  if (!finder) return;
  if (!finder.element) { closeFloatingWindow({ restoreFocus }); return; }
  window.clearTimeout(finder.timer);
  lastfmMatches.finder = null;
  finder.element.remove();
  markLastfmFinderRow();
  view?.lists.get(finder.section)?.list.sync();
}

async function loadLastfmSongs(finder) {
  const token = finder.token += 1;
  const text = finder.text;
  // Another name opened, or more was typed since: this reply is not for what is shown.
  const current = () => lastfmMatches.finder === finder && finder.token === token;
  try {
    const songs = await requestLastfmMatches(`matches/${finder.item.id}/songs?${new URLSearchParams({ q: text })}`);
    if (!current()) return;
    Object.assign(finder, { songs, searched: text, failed: false });
  } catch (error) {
    if (!current()) return;
    Object.assign(finder, { songs: null, searched: text, failed: true });
    showLastfmFailure(error);
  }
  const root = lastfmFinderRoot(finder);
  root.querySelector('[data-lastfm-offers]').innerHTML = lastfmOffersHtml(finder);
  root.querySelector('[data-lastfm-length]').textContent = lastfmLengthText(finder);
  if (finder.element) lastfmMatches.view.lists.get(finder.section)?.list.sync();
  else keepFloatingWindowOnScreen();
}

// Shows which song is chosen, in the rows that stand: replacing them would take the pressed one from under the pointer.
function showLastfmChoice(finder, choice) {
  if (lastfmMatches.finder !== finder) return;
  const root = lastfmFinderRoot(finder);
  root.querySelectorAll('[data-lastfm-song]').forEach((row) => {
    window.NavigationTree.setItemSelected(row, row.getAttribute('data-lastfm-song') === String(choice?.song?.id));
  });
  const none = root.querySelector('[data-lastfm-none]');
  none.setAttribute('aria-pressed', String(Boolean(choice && !choice.song)));
  const chosen = choice ? String(choice.song?.id ?? 'none') : null;
  root.querySelectorAll('[data-lastfm-undo]').forEach((button) => {
    const key = button.getAttribute('data-lastfm-undo');
    // The pressed Undo leaves; the keyboard stays at the song it stood beside.
    if (key !== chosen && button === document.activeElement) (key === 'none' ? none : button.previousElementSibling).focus({ preventScroll: true });
    button.hidden = key !== chosen;
    window.ButtonComponent.setDisabled(button, lastfmMatches.saving.has(finder.item.id));
  });
}

// The song's row (or "Not in my library", with no song) pressed: chosen, or, when it is the choice already, undone.
async function chooseLastfmSong(songId) {
  const { finder } = lastfmMatches;
  const { id, choice } = finder.item;
  if (lastfmMatches.saving.has(id)) return;
  const undo = Boolean(choice) && (choice.song?.id ?? null) === songId;
  lastfmMatches.saving.add(id);
  showLastfmChoice(finder, undo ? null : { song: songId === null ? null : { id: songId } });
  let reply = null;
  try {
    reply = await requestLastfmMatches(`matches/${id}/choice`, undo ? { method: 'DELETE' } : { method: 'PUT', body: { song_id: songId } });
  } catch (error) {
    showLastfmFailure(error);
  }
  lastfmMatches.saving.delete(id);
  if (reply) applyLastfmChoice(finder, reply);
  else showLastfmChoice(finder, finder.item.choice);
}

// Only the name's own rows and the numbers change; every other row stays as it is.
function applyLastfmChoice(finder, { item: saved, summary }) {
  setLastfmSummary({ ...lastfmMatches.summary, ...summary });
  const item = { ...saved, key: String(saved.id) };
  finder.item = item;
  showLastfmNumbers();
  const { view, finder: open } = lastfmMatches;
  if (open && open !== finder && open.item.id === item.id) open.item = item;
  if (open?.item.id === item.id) showLastfmChoice(open, item.choice);
  if (!view?.pages.has('yours')) return;
  for (const [section, page] of view.pages) {
    if (!page.loaded) continue;
    const index = page.items.findIndex((entry) => entry.id === item.id);
    if (index >= 0 && section === 'yours' && !item.choice) {
      page.items.splice(index, 1);
      page.total -= 1;
      if (lastfmMatches.finder?.element && lastfmMatches.finder.key === `yours:${item.id}`) closeLastfmFinder();
    } else if (index >= 0) {
      page.items[index] = item;
      const why = view.root.querySelector(`[data-lastfm-row="${section}:${item.id}"] > [data-cdt-column="why"]`);
      if (why) why.innerHTML = lastfmWhyHtml(item);
    } else if (section === (item.choice ? 'yours' : lastfmSectionOf(item))) {
      // The latest choice stands first; a name back in its section stands by its plays, on a page read already or not.
      const place = item.choice ? 0 : page.items.findIndex((entry) => entry.plays < item.plays || (entry.plays === item.plays && entry.id > item.id));
      page.total += 1;
      if (place >= 0) page.items.splice(place, 0, item);
      else if (!page.next) page.items.push(item);
    } else continue;
    renderLastfmList(view, section);
  }
}

function lastfmSectionOf(item) {
  return { other_version: 'version', several_recordings: 'split', artist_not_in_library: 'none', song_not_in_library: 'none',
    similar_title: 'need', same_title: 'need', wrong_album: 'need', related_artist: 'need' }[item.reason] || '';
}

// ---- Events, from the page's own click and input handlers ----

function handleLastfmMatchesClick(event) {
  const { view } = lastfmMatches;
  if (!view) return false;
  const pressed = (attribute) => event.target.closest(`[${attribute}]`);
  const song = pressed('data-lastfm-song');
  const undo = pressed('data-lastfm-undo');
  const retry = pressed('data-lastfm-retry');
  const toggle = event.target.closest('[data-utility-section-toggle^="lastfm:"]');
  // The whole row opens and closes its songs, not only the looking glass.
  const row = pressed('data-lastfm-find')?.closest('[data-lastfm-row]')
    || (event.target.closest('button, input, .lastfm-finder') ? null : pressed('data-lastfm-row'));
  if (undo) void chooseLastfmSong(lastfmMatches.finder.item.choice?.song?.id ?? null);
  else if (song || pressed('data-lastfm-none')) void chooseLastfmSong(song ? Number(song.getAttribute('data-lastfm-song')) : null);
  else if (toggle) toggleLastfmSection(toggle);
  else if (retry) void loadLastfmPage(retry.getAttribute('data-lastfm-retry'));
  else if (row) toggleLastfmFinder(row);
  else return false;
  return true;
}

function handleLastfmMatchesInput(event) {
  const { view, finder } = lastfmMatches;
  const { id, value } = event.target;
  const text = String(value || '').trim();
  if (view && id === 'lastfm-filter') {
    window.clearTimeout(view.timer);
    view.timer = window.setTimeout(() => filterLastfmLists(view, text), LASTFM_TYPING_MS);
    return true;
  }
  if (finder && id === 'lastfm-song-search') {
    window.clearTimeout(finder.timer);
    finder.text = text;
    finder.token += 1;
    finder.timer = window.setTimeout(() => void loadLastfmSongs(finder), LASTFM_TYPING_MS);
    return true;
  }
  return false;
}

// ---- Leaving ----

function disposeLastfmMatchesView() {
  const { view } = lastfmMatches;
  if (!view) return;
  closeLastfmFinder();
  window.clearTimeout(view.timer);
  view.observer.disconnect();
  [...view.lists.keys()].forEach((section) => disposeLastfmList(view, section));
  lastfmMatches.view = null;
}

// Another entry or another section of Settings took its place.
function releaseLastfmMatchesView() {
  if (lastfmMatches.view && !lastfmMatches.view.root.isConnected) disposeLastfmMatchesView();
}

// Settings closed: the next opening reads the numbers and the lists again.
function resetLastfmMatches() {
  lastfmMatches.view?.root.remove();
  disposeLastfmMatchesView();
  lastfmMatches.reading = null;
}
