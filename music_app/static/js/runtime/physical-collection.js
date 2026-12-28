/* Physical Collection: the records the signed-in user owns on a shelf, and the ones they want.
   Every record is one exact Discogs edition, picked by the user. The page covers the gallery inside the main
   surface and has its own address (#physical-collection). Its windows are FloatingWindows. */
const PHYSICAL_COLLECTION_HASH = '#physical-collection';
const PHYSICAL_SEARCH_DELAY_MS = 600;
const PHYSICAL_GRADES = [['', 'Not graded'], ['M', 'Mint'], ['NM', 'Near Mint'], ['VG+', 'Very Good Plus'], ['VG', 'Very Good'],
  ['G+', 'Good Plus'], ['G', 'Good'], ['F', 'Fair'], ['P', 'Poor']];
const PHYSICAL_SLEEVE_GRADES = [...PHYSICAL_GRADES, ['generic', 'Generic sleeve'], ['no_cover', 'No sleeve']];
const PHYSICAL_RATINGS = [0, 1, 2, 3, 4, 5];
const physicalCollection = {
  open: false, wants: false, member: null, members: [], items: [], total: 0, cursor: null, search: '', loading: false, failed: false,
  request: 0, searchTimer: null,
  // The shown collection's folders, and the one the list is narrowed to: null is every folder, 0 is no folder.
  folders: [], folder: null,
  // The open window's editions and what it shows them for.
  window: null,
};

async function physicalCollectionFetch(path, options = {}) {
  const response = await fetch(path, {
    method: options.method || 'GET', credentials: 'same-origin',
    headers: options.body ? { 'Content-Type': 'application/json' } : {},
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload?.error || `physical_collection_${response.status}`);
    error.code = String(payload?.error || '');
    throw error;
  }
  return payload;
}

function physicalCollectionErrorText(error) {
  return {
    discogs_not_configured: 'Discogs search is not set up on this server.',
    discogs_busy: 'Discogs is busy. Try again in a minute.',
    discogs_unreachable: 'Discogs cannot be reached right now.',
    folder_exists: 'You already have a folder with this name.',
  }[error?.code] || 'That did not work. Try again.';
}

// The Discogs mark opens the exact Discogs page (an edition, or an album's list of editions); with no page it is not drawn.
function physicalDiscogsLinkHtml(kind, id, subject = '') {
  if (!Number.isInteger(id) || id < 1) return '';
  const label = `Open ${subject || 'this'} on Discogs`;
  return `<a class="physical-discogs-mark" href="https://www.discogs.com/${kind}/${id}" target="_blank" rel="noopener noreferrer" aria-label="${escapeHtml(label)}"></a>`;
}

function physicalEditionLine(edition) {
  return [edition.format, edition.country, edition.year].filter(Boolean).join(' · ');
}

function physicalGradeLabel(item) {
  return [item.media, item.sleeve].some(Boolean) ? `${item.media || '–'} / ${{ generic: 'Generic', no_cover: 'None', not_graded: '–' }[item.sleeve] || item.sleeve || '–'}` : '';
}

function physicalStars(rating) {
  return rating ? '★'.repeat(rating) + '☆'.repeat(5 - rating) : '';
}

/* ---- The page ---- */

function physicalCollectionPageElement() {
  let page = document.getElementById('physical-collection-page');
  if (page) return page;
  page = document.createElement('section');
  page.id = 'physical-collection-page';
  page.className = 'physical-collection-page';
  page.hidden = true;
  page.setAttribute('aria-labelledby', 'physical-collection-title');
  page.innerHTML = '<div class="gallery-bar page-gallery-bar physical-collection-bar" data-gallery-bar data-gallery-bar-instance="physical-collection"></div>'
    + '<div class="physical-collection-controls" data-physical-controls></div>'
    + '<div class="physical-collection-scroll" data-physical-scroll tabindex="-1"><div class="album-row physical-collection-grid" data-physical-grid></div>'
    + '<p class="physical-collection-empty" data-physical-empty role="status" hidden></p>'
    + '<p class="physical-collection-credit"><a href="https://www.discogs.com/" target="_blank" rel="noopener noreferrer">Data provided by Discogs</a></p></div>';
  document.getElementById('shell-main-surface').append(page);
  page.querySelector('[data-physical-scroll]').addEventListener('scroll', (event) => {
    const scroller = event.currentTarget;
    if (physicalCollection.cursor && !physicalCollection.loading && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 600) loadPhysicalCollectionPage(false);
  }, { passive: true });
  page.addEventListener('choice-select-change', (event) => {
    if (event.detail.name === 'physical-folder') {
      physicalCollection.folder = event.detail.value === '' ? null : Number(event.detail.value);
      loadPhysicalCollectionPage(true);
      return;
    }
    if (event.detail.name !== 'physical-member') return;
    physicalCollection.member = Number(event.detail.value) || null;
    physicalCollection.wants = false;
    physicalCollection.folder = null;
    syncPhysicalCollectionControls();
    loadPhysicalCollectionPage(true);
  });
  page.addEventListener('input', (event) => {
    if (!event.target.matches('[data-physical-page-search]')) return;
    clearTimeout(physicalCollection.searchTimer);
    physicalCollection.searchTimer = setTimeout(() => {
      physicalCollection.search = event.target.value.trim();
      loadPhysicalCollectionPage(true);
    }, 300);
  });
  page.addEventListener('keydown', handleChoiceSelectKeyDown);
  return page;
}

function physicalCollectionViewsOwn() {
  return !physicalCollection.member || physicalCollection.members.find((member) => member.account_id === physicalCollection.member)?.is_self === true;
}

function physicalCollectionCountText() {
  return physicalCollection.failed ? '' : `${physicalCollection.total.toLocaleString('en-US')} ${physicalCollection.total === 1 ? 'record' : 'records'}`;
}

// The header (title, count, back on a phone) and the controls row (whose, which list, search, add).
function renderPhysicalCollectionChrome() {
  const page = physicalCollectionPageElement();
  const back = ButtonComponent.renderActionButton({
    presentation: 'bare', ariaLabel: 'Back', title: 'Back', icon: 'back', className: 'physical-collection-back', attributes: { 'data-physical-close-page': '1' },
  });
  page.querySelector('[data-gallery-bar]').innerHTML = buildGalleryBarContentsHtml({
    pageHeading: true, leadingHtml: back, title: 'Physical Collection', titleId: 'physical-collection-title',
    summary: physicalCollectionCountText(), summaryId: 'physical-collection-summary', summaryLive: 'polite',
  });
  const members = physicalCollection.members.length > 1 ? buildChoiceSelectHtml({
    name: 'physical-member', label: 'Whose collection', className: 'physical-collection-member',
    value: physicalCollection.member || physicalCollection.members.find((member) => member.is_self)?.account_id,
    options: physicalCollection.members.map((member) => ({ value: member.account_id, label: member.is_self ? 'My collection' : member.display_name })),
  }) : '';
  const controls = page.querySelector('[data-physical-controls]');
  // The search field is kept, with its text and focus; the rest of the row is redrawn.
  const search = controls.querySelector('[data-physical-page-search]');
  const searching = search && document.activeElement === search;
  controls.innerHTML = `${members}${ButtonComponent.renderTextSwitch({ attribute: 'data-physical-list', label: 'List', onLabel: 'Collection', offLabel: 'Want list', choice: true })}`
    + '<span class="physical-collection-folder" data-physical-folder-filter hidden></span>'
    + ButtonComponent.renderActionButton({ ariaLabel: 'Rename or delete this folder', title: 'Rename or delete this folder', icon: 'edit', attributes: { 'data-physical-folder-edit': '1', hidden: 'hidden' } })
    + '<input class="utility-search-input physical-collection-search" type="search" data-physical-page-search placeholder="Search this list" aria-label="Search this list" autocomplete="off">'
    + ButtonComponent.renderActionButton({ ariaLabel: 'Add record', title: 'Add record', iconClass: 'physical-add-icon', attributes: { 'data-physical-add': '1' } });
  if (search) controls.querySelector('[data-physical-page-search]').replaceWith(search);
  if (searching) search.focus({ preventScroll: true });
  syncPhysicalCollectionControls();
}

// Which list is shown, and whether records can be added: only to one's own lists.
function syncPhysicalCollectionControls() {
  const page = physicalCollectionPageElement();
  ButtonComponent.syncTextSwitch(page.querySelector('.ui-text-switch'), !physicalCollection.wants);
  page.querySelector('[data-physical-add]').hidden = !physicalCollectionViewsOwn();
  syncPhysicalFolderFilter();
}

// The folder filter: shown for a collection that has folders, redrawn only when the folders or the choice change.
function syncPhysicalFolderFilter() {
  const slot = physicalCollectionPageElement().querySelector('[data-physical-folder-filter]');
  const shown = !physicalCollection.wants && physicalCollection.folders.length > 0;
  const key = shown ? JSON.stringify([physicalCollection.folders, physicalCollection.folder]) : '';
  slot.hidden = !shown;
  physicalCollectionPageElement().querySelector('[data-physical-folder-edit]').hidden = !(shown && physicalCollection.folder > 0 && physicalCollectionViewsOwn());
  if (slot.dataset.shown === key) return;
  slot.dataset.shown = key;
  slot.innerHTML = shown ? buildChoiceSelectHtml({
    name: 'physical-folder', label: 'Folder', value: physicalCollection.folder ?? '',
    options: [{ value: '', label: 'All folders' }, { value: 0, label: 'No folder' },
      ...physicalCollection.folders.map((folder) => ({ value: folder.id, label: folder.name, text: `${folder.name} (${folder.records})` }))],
  }) : '';
}

function buildPhysicalCardHtml(item, index, own) {
  const picture = item.cover_url || item.thumbnail_url;
  const artbox = buildAlbumArtboxHtml({
    state: picture ? 'ready' : 'empty', label: `${item.title} cover`,
    coverHtml: picture ? `<img src="${escapeHtml(picture)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : '',
  });
  const display = usesMobilePageLayout() ? 'list' : 'cards';
  // A record whose album is in the library opens that album; one without files opens its own window (the owner's only).
  const cover = item.album || own
    ? `<button class="album-card__artbox-trigger cover" type="button" data-physical-record="${index}" aria-label="Open ${escapeHtml(item.title)}">${artbox}</button>`
    : `<div class="album-card__artbox-trigger cover">${artbox}</div>`;
  const folder = physicalCollection.folders.find((entry) => entry.id === item.folder_id)?.name;
  const status = [folder, physicalStars(item.rating), physicalGradeLabel(item), item.album ? '' : 'No files'].filter(Boolean).join(' · ');
  return `<section class="album-card physical-card" data-gallery-display="${display}" data-physical-card="${index}">${cover}`
    + `<div class="album-body gallery-card-info"><h3 class="album-title">${escapeHtml(item.title)}</h3>`
    + `<div class="album-meta-row"><div class="album-subtitle gallery-card__metadata"><span class="gallery-card__artist">${escapeHtml(item.artist)}</span></div></div>`
    + `<p class="physical-card__edition">${escapeHtml(physicalEditionLine(item))}<br>${escapeHtml([item.label, item.catalog_number].filter(Boolean).join(' '))}</p>`
    + `${status ? `<p class="physical-card__status">${escapeHtml(status)}</p>` : ''}</div></section>`;
}

function renderPhysicalCollectionItems() {
  const page = physicalCollectionPageElement();
  const own = physicalCollectionViewsOwn();
  page.querySelector('[data-physical-grid]').innerHTML = physicalCollection.items.map((item, index) => buildPhysicalCardHtml(item, index, own)).join('');
  const empty = page.querySelector('[data-physical-empty]');
  const message = physicalCollection.failed ? 'This list cannot be loaded right now.'
    : physicalCollection.loading || physicalCollection.items.length ? ''
      : physicalCollection.search ? 'No match found'
        : physicalCollection.wants ? 'No records in this want list yet.'
          : physicalCollection.folder !== null && physicalCollection.total ? (physicalCollection.folder ? 'No records in this folder.' : 'Every record is in a folder.') : own ? 'No records yet. Use + to add your first one.' : 'No records in this collection yet.';
  empty.textContent = message;
  empty.hidden = !message;
  page.querySelector('.physical-collection-credit').hidden = !physicalCollection.items.length;
}

// Loads the open list: its first page, or the page after the last one shown.
async function loadPhysicalCollectionPage(fromStart) {
  const request = ++physicalCollection.request;
  const query = new URLSearchParams({ list: physicalCollection.wants ? 'wants' : 'collection' });
  if (physicalCollection.member && !physicalCollectionViewsOwn()) query.set('member', String(physicalCollection.member));
  if (physicalCollection.search) query.set('q', physicalCollection.search);
  if (physicalCollection.folder !== null && !physicalCollection.wants) query.set('folder', String(physicalCollection.folder));
  if (!fromStart && physicalCollection.cursor) query.set('cursor', physicalCollection.cursor);
  physicalCollection.loading = true;
  try {
    const page = await physicalCollectionFetch(`/api/physical-collection?${query}`);
    if (request !== physicalCollection.request) return;
    physicalCollection.items = fromStart ? page.items : [...physicalCollection.items, ...page.items];
    physicalCollection.total = page.total;
    if (page.folders) {
      physicalCollection.folders = page.folders;
      // A folder removed meanwhile (here or on Discogs) cannot stay the filter.
      if (physicalCollection.folder > 0 && !page.folders.some((folder) => folder.id === physicalCollection.folder)) {
        physicalCollection.folder = null;
        loadPhysicalCollectionPage(true);
        return;
      }
    }
    physicalCollection.cursor = page.next_cursor;
    physicalCollection.failed = false;
  } catch (_error) {
    if (request !== physicalCollection.request) return;
    if (fromStart) { physicalCollection.items = []; physicalCollection.failed = true; }
    physicalCollection.cursor = null;
  }
  physicalCollection.loading = false;
  if (!physicalCollection.open) return;
  physicalCollectionPageElement().querySelector('#physical-collection-summary').textContent = physicalCollectionCountText();
  syncPhysicalFolderFilter();
  renderPhysicalCollectionItems();
  if (fromStart) physicalCollectionPageElement().querySelector('[data-physical-scroll]').scrollTop = 0;
}

function syncPhysicalCollectionRailButtons() {
  document.querySelectorAll('[data-open-physical-collection]').forEach((button) => {
    button.classList.toggle('is-active', physicalCollection.open);
    button.setAttribute('aria-pressed', String(physicalCollection.open));
  });
}

function showPhysicalCollectionPage() {
  if (physicalCollection.open) return;
  physicalCollection.open = true;
  Object.assign(physicalCollection, { wants: false, member: null, items: [], total: 0, cursor: null, search: '', failed: false });
  const page = physicalCollectionPageElement();
  page.querySelector('[data-physical-page-search]')?.remove();
  page.hidden = false;
  document.getElementById('shell-main-surface').classList.add('has-physical-collection-page');
  syncPhysicalCollectionRailButtons();
  renderPhysicalCollectionChrome();
  renderPhysicalCollectionItems();
  page.querySelector('[data-physical-scroll]').focus({ preventScroll: true });
  loadPhysicalCollectionPage(true);
  // A connected user's lists are checked against Discogs; the page shows the saved ones meanwhile.
  if (typeof refreshDiscogsCollection === 'function') refreshDiscogsCollection();
  physicalCollectionFetch('/api/physical-collection/members').then((payload) => {
    physicalCollection.members = payload.members || [];
    if (physicalCollection.open) renderPhysicalCollectionChrome();
  }).catch(() => {});
}

function hidePhysicalCollectionPage() {
  if (!physicalCollection.open) return;
  physicalCollection.open = false;
  physicalCollection.request += 1;
  closeFloatingWindow({ restoreFocus: false });
  physicalCollectionPageElement().hidden = true;
  document.getElementById('shell-main-surface').classList.remove('has-physical-collection-page');
  syncPhysicalCollectionRailButtons();
}

// The page follows the address: Back closes it, Forward or a reload at its address opens it.
function syncPhysicalCollectionPageWithAddress() {
  if (window.location.hash === PHYSICAL_SCANNER_HASH) { openPhysicalScanner(); return; }
  endPhysicalScanner();
  if (window.location.hash === PHYSICAL_COLLECTION_HASH) showPhysicalCollectionPage();
  else hidePhysicalCollectionPage();
}

function openPhysicalCollectionPage() {
  if (window.location.hash !== PHYSICAL_COLLECTION_HASH) {
    const url = new URL(window.location.href);
    url.hash = PHYSICAL_COLLECTION_HASH;
    window.history.pushState(window.history.state, '', url);
  }
  showPhysicalCollectionPage();
}

function closePhysicalCollectionPage() {
  // The entry this page pushed is left by going back; an address opened directly has none, so the hash is dropped.
  if (window.location.hash === PHYSICAL_COLLECTION_HASH && window.history.length > 1) window.history.back();
  else hidePhysicalCollectionPage();
}

/* ---- Edition rows, shared by the Add record and Find edition windows ---- */

function buildPhysicalEditionRowHtml(edition, mode) {
  const title = mode === 'album' ? physicalEditionLine(edition) || edition.title : edition.title;
  const detail = mode === 'album' ? [edition.label, edition.catalog_number].filter(Boolean).join(' ')
    : [edition.artist, physicalEditionLine(edition), edition.catalog_number].filter(Boolean).join(' · ');
  const art = edition.thumbnail_url
    ? `<img src="${escapeHtml(edition.thumbnail_url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : '';
  const mark = (kind, on, label) => ButtonComponent.renderActionButton({
    presentation: 'bare', ariaLabel: label, title: label,
    className: `physical-mark physical-mark--${kind}${on ? ' is-on' : ''}`, iconClass: 'physical-mark__icon',
    attributes: { [`data-physical-${kind}`]: String(edition.release_id), 'aria-pressed': String(on) },
  });
  return `<div class="navigation-tree-item physical-edition-row" role="listitem"><span class="navigation-tree-artwork physical-edition-row__art">${art}</span>`
    + `<span class="navigation-tree-label physical-edition-row__text"><span class="utility-list-item-title" data-hover-label>${escapeHtml(title)}</span>`
    + `<span class="utility-list-item-meta" data-hover-label>${escapeHtml(detail)}</span></span>`
    + physicalDiscogsLinkHtml('release', edition.release_id, 'this edition')
    + (mode === 'compare' ? '' : mark('own', edition.owned, edition.owned ? 'In your collection. Add another copy' : 'Add to collection')
    + mark('want', edition.wanted, edition.wanted ? 'In your want list. Remove' : 'Add to want list')) + '</div>';
}

function renderPhysicalWindowEditions(message = '') {
  const open = physicalCollection.window;
  if (!open?.list?.isConnected) return;
  const narrow = String(open.narrow || '').toLowerCase();
  const shown = narrow ? open.editions.filter((edition) => `${edition.label} ${edition.catalog_number} ${edition.title}`.toLowerCase().includes(narrow)) : open.editions;
  // A redraw replaces the pressed button; focus goes to its replacement, or to the window, never to the page beneath.
  const focused = open.list.contains(document.activeElement) ? document.activeElement : null;
  const focusedMark = focused && ['data-physical-own', 'data-physical-want'].map((name) => (focused.hasAttribute(name) ? `[${name}="${focused.getAttribute(name)}"]` : '')).join('');
  open.list.innerHTML = shown.map((edition) => buildPhysicalEditionRowHtml(edition, open.mode)).join('')
    || `<p class="navigation-tree-empty" role="status">${escapeHtml(message || 'No match found')}</p>`;
  if (focused) ((focusedMark && open.list.querySelector(focusedMark)) || open.list.closest('.floating-window')).focus({ preventScroll: true });
}

async function loadPhysicalWindowEditions(path) {
  const open = physicalCollection.window;
  const request = ++open.request;
  open.list.setAttribute('aria-busy', 'true');
  let message = '';
  try {
    const payload = await physicalCollectionFetch(path);
    if (physicalCollection.window !== open || request !== open.request) return null;
    open.editions = payload.editions || [];
    open.list.removeAttribute('aria-busy');
    renderPhysicalWindowEditions();
    return payload;
  } catch (error) {
    if (physicalCollection.window !== open || request !== open.request) return null;
    open.editions = [];
    message = physicalCollectionErrorText(error);
  }
  open.list.removeAttribute('aria-busy');
  renderPhysicalWindowEditions(message);
  return null;
}

function physicalFilterSelectsHtml(choices = {}, chosen = {}) {
  return [['format', 'Any format'], ['country', 'Any country'], ['year', 'Any year']].map(([name, any]) => buildChoiceSelectHtml({
    name: `physical-${name}`, label: any.replace('Any ', ''), value: chosen[name] || '',
    options: [{ value: '', label: any }, ...(choices[name] || []).map((value) => ({ value, label: value }))],
  })).join('');
}

function openPhysicalWindow({ title, bodyHtml, anchor, mode }) {
  const opened = openFloatingWindow({ title, bodyHtml, anchor, onClose: () => { physicalCollection.window = null; } });
  physicalCollection.window = { mode, editions: [], narrow: '', request: 0, body: opened.body, list: opened.body.querySelector('[data-physical-editions]') };
  return opened;
}

// `scan`: an entry of the scanned list to search for. With nothing typed the window shows that list.
function openPhysicalAddWindow(anchor, scan = null) {
  const opened = openPhysicalWindow({
    title: 'Add record', anchor, mode: 'search',
    bodyHtml: '<form class="physical-window-fields" data-physical-search-form><div class="physical-window-search"><input class="utility-search-input physical-window-input" type="search" name="q" autofocus'
      + ` placeholder="Barcode, catalogue number, artist or title" aria-label="Search Discogs" autocomplete="off">${ButtonComponent.renderButton({ label: 'Scan', attributes: { 'data-physical-scan': '1' } })}</div>`
      + `<div class="physical-scan-choices" data-physical-scan-choices hidden></div><p class="physical-scan-message" data-physical-scan-message role="status"></p><div class="physical-window-filters" data-physical-filters>${physicalFilterSelectsHtml()}</div></form>`
      + '<div class="physical-edition-list" data-physical-editions role="list" hidden></div><div class="physical-edition-list" data-physical-scans role="list" hidden></div>',
  });
  const own = physicalCollection.window;
  const field = opened.body.querySelector('input[name="q"]');
  const chosen = { format: '', country: '', year: '' };
  let timer = null;
  let searched = '';
  // Either the editions of what was typed, or the scanned list.
  const showSearch = (searching) => {
    own.list.hidden = !searching;
    opened.body.querySelector('[data-physical-filters]').hidden = !searching;
    const scans = opened.body.querySelector('.physical-edition-list:not([data-physical-editions])');
    scans.toggleAttribute('data-physical-scans', !searching);
    scans.hidden = searching || !physicalScans.items.length;
    if (!searching) { renderPhysicalScans(); followPhysicalScans(); }
  };
  own.showScan = (entry) => {
    clearTimeout(timer);
    field.value = entry.query;
    own.scan = entry;
    own.editions = entry.editions;
    showSearch(true);
    renderPhysicalWindowEditions(entry.searched ? '' : 'Discogs did not answer. Try again in a minute.');
  };
  const search = async () => {
    clearTimeout(timer);
    const text = field.value.trim();
    if (own.scan && text !== own.scan.query) own.scan = null;
    showSearch(Boolean(text));
    if (!text) return;
    if (text !== searched) Object.assign(chosen, { format: '', country: '', year: '' });
    const unfiltered = !chosen.format && !chosen.country && !chosen.year;
    const payload = await loadPhysicalWindowEditions(`/api/physical-collection/editions/search?${new URLSearchParams({ q: text, ...chosen })}`);
    // The filters offer what the unfiltered answer holds; a filtered answer keeps those lists.
    if (payload && unfiltered) {
      searched = text;
      const values = (name, pick) => [...new Set(payload.editions.flatMap(pick).map((value) => String(value || '').trim()).filter(Boolean))].sort();
      opened.body.querySelector('[data-physical-filters]').innerHTML = physicalFilterSelectsHtml({
        format: values('format', (edition) => String(edition.format || '').split(',')),
        country: values('country', (edition) => [edition.country]),
        year: values('year', (edition) => [edition.year]),
      }, chosen);
    }
  };
  opened.body.addEventListener('choice-select-change', (event) => {
    chosen[event.detail.name.replace('physical-', '')] = event.detail.value;
    search();
  });
  opened.body.querySelector('form').addEventListener('submit', (event) => { event.preventDefault(); search(); });
  opened.body.querySelector('[data-physical-scan]').addEventListener('click', () => {
    if (usesMobilePageLayout()) openPhysicalScanner();
    else showPhysicalScanChoices(opened.body.querySelector('[data-physical-scan-choices]'));
  });
  field.addEventListener('input', () => {
    clearTimeout(timer);
    if (field.value.trim().length >= 3) timer = setTimeout(search, PHYSICAL_SEARCH_DELAY_MS);
    else if (!field.value.trim()) search();
  });
  physicalScanMessage('');
  showSearch(false);
  if (scan) own.showScan(scan);
  showPhysicalScans();
}

function openPhysicalAlbumWindow(album, anchor) {
  const artist = String(album.album_artist || album.artist || '');
  const title = String(album.name || '');
  const filterHtml = physicalFilterSelectsHtml;
  const opened = openPhysicalWindow({
    title: 'Find edition', anchor, mode: 'album',
    bodyHtml: '<div class="physical-window-fields"><input class="utility-search-input physical-window-input" type="search" data-physical-narrow'
      + ` placeholder="Catalogue number or label" aria-label="Catalogue number or label" autocomplete="off"><div class="physical-window-filters" data-physical-filters>${filterHtml()}</div></div>`
      + '<div class="physical-edition-list" data-physical-editions role="list"></div>',
  });
  const chosen = { format: '', country: '', year: '' };
  const load = async () => {
    const payload = await loadPhysicalWindowEditions(`/api/physical-collection/editions/for-album?${new URLSearchParams({ artist, title, ...chosen })}`);
    // The first answer names the formats, countries and years this album has; later answers keep those lists.
    if (payload?.choices && !opened.body.dataset.physicalChoices) {
      opened.body.dataset.physicalChoices = '1';
      opened.body.querySelector('[data-physical-filters]').innerHTML = filterHtml(payload.choices, chosen);
      // The mark beside the title opens this album's list of editions on Discogs.
      const master = payload.editions.find((edition) => edition.master_id)?.master_id;
      opened.setTitleTrailing(physicalDiscogsLinkHtml('master', master, 'the editions of this album'));
    }
  };
  opened.body.addEventListener('choice-select-change', (event) => {
    chosen[event.detail.name.replace('physical-', '')] = event.detail.value;
    load();
  });
  opened.body.querySelector('[data-physical-narrow]').addEventListener('input', (event) => {
    physicalCollection.window.narrow = event.target.value.trim();
    renderPhysicalWindowEditions();
  });
  load();
}

// A change to the lists: the open page reloads from its start and every drawn album is checked again.
function physicalCollectionChanged() {
  refreshPhysicalAlbumMarks();
  if (physicalCollection.open) loadPhysicalCollectionPage(true);
}

async function addPhysicalCopy(releaseId, secondCopy = false) {
  try {
    await physicalCollectionFetch('/api/physical-collection/copies', { method: 'POST', body: {
      // A record added while the list shows one folder goes into that folder.
      release_id: releaseId, second_copy: secondCopy, ...(physicalCollection.folder > 0 && physicalCollectionViewsOwn() ? { folder: physicalCollection.folder } : {}),
    } });
  } catch (error) {
    if (error.code !== 'already_owned') { showToast(physicalCollectionErrorText(error), 'error'); return false; }
    const again = await showAppConfirmDialog({ title: 'Already in your collection', message: 'Add a second copy of this edition?', acceptLabel: 'Add second copy', cancelLabel: 'Cancel' });
    return again ? addPhysicalCopy(releaseId, true) : false;
  }
  const edition = physicalCollection.window?.editions.find((item) => item.release_id === releaseId);
  if (edition) Object.assign(edition, { owned: true, wanted: false });
  renderPhysicalWindowEditions();
  physicalCollectionChanged();
  return true;
}

async function togglePhysicalWant(releaseId) {
  const edition = physicalCollection.window?.editions.find((item) => item.release_id === releaseId);
  const wanted = edition ? !edition.wanted : false;
  try {
    await physicalCollectionFetch(`/api/physical-collection/wants/${releaseId}`, { method: wanted ? 'PUT' : 'DELETE' });
  } catch (error) {
    showToast(physicalCollectionErrorText(error), 'error');
    return;
  }
  if (edition) edition.wanted = wanted;
  renderPhysicalWindowEditions();
  if (physicalCollection.open && physicalCollection.wants) loadPhysicalCollectionPage(true);
}

/* ---- One record of the page ---- */

function openPhysicalRecordWindow(item, anchor, wants = physicalCollection.wants) {
  const title = [physicalEditionLine(item), item.catalog_number].filter(Boolean).join(' · ') || item.title;
  if (wants) {
    const opened = openFloatingWindow({
      title, anchor, trailingHtml: physicalDiscogsLinkHtml('release', item.release_id, 'this edition'),
      bodyHtml: `<div class="physical-window-actions">${ButtonComponent.renderButton({ label: 'Remove', attributes: { 'data-physical-unwant': String(item.release_id) } })}`
        + `${ButtonComponent.renderButton({ label: 'Add to collection', variant: 'primary', attributes: { 'data-physical-move': String(item.release_id) } })}</div>`,
    });
    opened.body.querySelector('button')?.focus({ preventScroll: true });
    return;
  }
  const grades = (name, label, options, value) => buildChoiceSelectHtml({
    name, label, value, options: options.map(([grade, text]) => ({ value: grade, label: `${label}: ${text}`, text })),
  });
  const form = openFloatingWindow({
    title, anchor, trailingHtml: physicalDiscogsLinkHtml('release', item.release_id, 'this edition'),
    bodyHtml: `<form class="physical-window-fields" data-physical-copy-form="${item.copy_id}"><div class="physical-window-filters physical-window-filters--two">`
      + `${grades('physical-media', 'Media', PHYSICAL_GRADES, item.media)}${grades('physical-sleeve', 'Sleeve', PHYSICAL_SLEEVE_GRADES, item.sleeve)}</div><div class="physical-window-filters physical-window-filters--two">`
      + buildChoiceSelectHtml({
        name: 'physical-rating', label: 'Rating', value: item.rating,
        options: PHYSICAL_RATINGS.map((rating) => ({ value: rating, label: `Rating: ${physicalStars(rating) || 'none'}`, text: physicalStars(rating) || 'Not rated' })),
      })
      + buildChoiceSelectHtml({
        name: 'physical-copy-folder', label: 'Folder', value: item.folder_id || 0,
        options: [{ value: 0, label: 'Folder: none', text: 'No folder' },
          ...physicalCollection.folders.map((folder) => ({ value: folder.id, label: `Folder: ${folder.name}`, text: folder.name })),
          { value: 'new', label: 'Folder: new', text: 'New folder…' }],
      })
      + '</div><input class="utility-search-input physical-window-input" type="text" name="folder_name" maxlength="100" placeholder="New folder name" aria-label="New folder name" autocomplete="off" hidden>'
      + `<input class="utility-search-input physical-window-input" type="text" name="notes" maxlength="2000" value="${escapeHtml(item.notes)}" placeholder="Notes" aria-label="Notes" autocomplete="off">`
      + `<div class="physical-window-actions">${ButtonComponent.renderButton({ label: 'Remove', attributes: { 'data-physical-remove': String(item.copy_id) } })}`
      + `${ButtonComponent.renderButton({ label: 'Save', variant: 'primary', type: 'submit' })}</div></form>`,
  }).body.querySelector('form');
  form.addEventListener('choice-select-change', (event) => {
    if (event.detail.name !== 'physical-copy-folder') return;
    form.elements.folder_name.hidden = event.detail.value !== 'new';
    if (event.detail.value === 'new') form.elements.folder_name.focus({ preventScroll: true });
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const value = (name) => form.querySelector(`[data-choice-select="${name}"]`).getAttribute('data-choice-value') || '';
    try {
      let folder = value('physical-copy-folder');
      if (folder === 'new') {
        const name = form.elements.folder_name.value.trim();
        if (!name) { form.elements.folder_name.focus({ preventScroll: true }); return; }
        folder = (await physicalCollectionFetch('/api/physical-collection/folders', { method: 'POST', body: { name } })).id;
      }
      await physicalCollectionFetch(`/api/physical-collection/copies/${item.copy_id}`, {
        method: 'PATCH', body: { media: value('physical-media'), sleeve: value('physical-sleeve'), notes: form.elements.notes.value, rating: Number(value('physical-rating')), folder: Number(folder) || 0 },
      });
    } catch (error) {
      showToast(physicalCollectionErrorText(error), 'error');
      return;
    }
    closeFloatingWindow();
    loadPhysicalCollectionPage(true);
  });
}

// Rename or delete the folder the list is narrowed to.
function openPhysicalFolderWindow(anchor) {
  const folder = physicalCollection.folders.find((entry) => entry.id === physicalCollection.folder);
  if (!folder) return;
  const form = openFloatingWindow({
    title: 'Folder', anchor,
    bodyHtml: `<form class="physical-window-fields"><input class="utility-search-input physical-window-input" type="text" name="name" maxlength="100" value="${escapeHtml(folder.name)}" aria-label="Folder name" autocomplete="off" autofocus>`
      + `<div class="physical-window-actions">${ButtonComponent.renderButton({ label: 'Delete', attributes: { 'data-physical-folder-delete': '1' } })}`
      + `${ButtonComponent.renderButton({ label: 'Save', variant: 'primary', type: 'submit' })}</div></form>`,
  }).body.querySelector('form');
  const change = async (options) => {
    try {
      await physicalCollectionFetch(`/api/physical-collection/folders/${folder.id}`, options);
    } catch (error) {
      showToast(physicalCollectionErrorText(error), 'error');
      return;
    }
    closeFloatingWindow();
    loadPhysicalCollectionPage(true);
  };
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const name = form.elements.name.value.trim();
    if (name) change({ method: 'PATCH', body: { name } });
    else form.elements.name.focus({ preventScroll: true });
  });
  form.querySelector('[data-physical-folder-delete]').addEventListener('click', async () => {
    const confirmed = await showAppConfirmDialog({
      title: `Delete the folder “${folder.name}”?`, message: 'Its records stay in your collection, in no folder. A connected Discogs account loses the folder too, and keeps the records.',
      acceptLabel: 'Delete', cancelLabel: 'Cancel', danger: true,
    });
    if (confirmed) change({ method: 'DELETE' });
  });
}

async function removePhysicalCopy(copyId) {
  const confirmed = await showAppConfirmDialog({ title: 'Remove this record?', message: 'It leaves your physical collection. Your files are not touched.', acceptLabel: 'Remove', cancelLabel: 'Cancel', danger: true });
  if (!confirmed) return;
  try {
    await physicalCollectionFetch(`/api/physical-collection/copies/${copyId}`, { method: 'DELETE' });
  } catch (error) {
    showToast(physicalCollectionErrorText(error), 'error');
    return;
  }
  closeFloatingWindow();
  physicalCollectionChanged();
}

async function removePhysicalWant(releaseId) {
  try {
    await physicalCollectionFetch(`/api/physical-collection/wants/${releaseId}`, { method: 'DELETE' });
  } catch (error) {
    showToast(physicalCollectionErrorText(error), 'error');
    return;
  }
  closeFloatingWindow();
  loadPhysicalCollectionPage(true);
}

// The want list gets the edition first, so a failure half way leaves the record in the collection.
async function movePhysicalCopyToWants(item) {
  try {
    await physicalCollectionFetch(`/api/physical-collection/wants/${item.release_id}`, { method: 'PUT' });
    await physicalCollectionFetch(`/api/physical-collection/copies/${item.copy_id}`, { method: 'DELETE' });
  } catch (error) {
    showToast(physicalCollectionErrorText(error), 'error');
  }
  physicalCollectionChanged();
}

// Right-click on a record of one's own lists: the shared card menu, with this record's actions.
function showPhysicalCardMenu(event) {
  const card = event.target.closest?.('.physical-card');
  if (!card) return;
  event.preventDefault();
  event.stopImmediatePropagation();
  const item = physicalCollection.items[Number(card.getAttribute('data-physical-card'))];
  if (!item || !physicalCollectionViewsOwn() || usesMobilePageLayout()) return;
  const menu = ensureAlbumCardContextMenu();
  menu.dataset.menuKind = 'physical';
  menu.physicalItem = item;
  menu.physicalCard = card;
  const row = (action, label) => `<button type="button" class="album-card-context-menu-item" data-physical-menu="${action}">${label}</button>`;
  menu.innerHTML = physicalCollection.wants
    ? row('to-collection', 'Move to Collection') + row('unwant', 'Remove from Want list')
    : row('edit', 'Grades and notes') + row('to-wants', 'Move to Want list') + row('remove', 'Remove from Physical Collection');
  menu.hidden = false;
  placePointerMenu(menu, event.clientX, event.clientY);
  recordPointerMenuScrollOrigin(menu, event.clientX, event.clientY);
}

/* ---- Clicks ---- */

// Returns true when the click belonged to the physical collection.
function handlePhysicalCollectionClick(event) {
  const target = event.target;
  const pick = (attribute) => target.closest?.(`[${attribute}]`);
  const number = (element, attribute) => Number(element.getAttribute(attribute));
  let element;
  if ((element = pick('data-open-physical-collection'))) {
    if (typeof isArtistsDrawerMobileViewport === 'function' && isArtistsDrawerMobileViewport()) closeArtistsDrawer({ restoreFocus: false });
    if (physicalCollection.open) closePhysicalCollectionPage();
    else openPhysicalCollectionPage();
  } else if ((element = pick('data-physical-album-action'))) {
    const album = getCurrentTrackModalAlbum();
    if (album) openPhysicalAlbumWindow(album, element);
  } else if (pick('data-physical-close-page')) closePhysicalCollectionPage();
  else if ((element = pick('data-physical-list'))) {
    const wants = element.getAttribute('data-physical-list') === 'off';
    if (wants !== physicalCollection.wants) {
      physicalCollection.wants = wants;
      syncPhysicalCollectionControls();
      loadPhysicalCollectionPage(true);
    }
  } else if ((element = pick('data-physical-add'))) openPhysicalAddWindow(element);
  else if ((element = pick('data-physical-folder-edit'))) openPhysicalFolderWindow(element);
  else if ((element = pick('data-physical-record'))) {
    const item = physicalCollection.items[number(element, 'data-physical-record')];
    if (item?.album) // Only the identity is known here: preview_only has Album Details load the album itself.
      openTrackModal({ preview_only: true, key: item.album.album_key, name: item.album.title, album_artist: item.album.artist, artist: item.album.artist });
    else if (item) openPhysicalRecordWindow(item, element);
  } else if ((element = pick('data-physical-menu'))) {
    const menu = element.closest('.album-card-context-menu');
    const item = menu.physicalItem;
    const action = element.getAttribute('data-physical-menu');
    hideAlbumCardContextMenu();
    if (action === 'edit') openPhysicalRecordWindow(item, menu.physicalCard, false);
    else if (action === 'remove') removePhysicalCopy(item.copy_id);
    else if (action === 'to-wants') movePhysicalCopyToWants(item);
    else if (action === 'to-collection') addPhysicalCopy(item.release_id);
    else if (action === 'unwant') removePhysicalWant(item.release_id);
  } else if (physicalCollectionViewsOwn() && (element = target.closest?.('.physical-card .album-body'))) {
    // The text of one's own record opens its window (grades, notes, remove); its cover opens the album.
    const card = element.closest('.physical-card');
    const item = physicalCollection.items[number(card, 'data-physical-card')];
    if (item) openPhysicalRecordWindow(item, card);
  } else if ((element = pick('data-physical-scan-action'))) handlePhysicalScanAction(element);
  else if ((element = pick('data-physical-own'))) {
    const scan = physicalCollection.window?.scan;
    if (scan) choosePhysicalScanEdition(scan, number(element, 'data-physical-own'));
    else addPhysicalCopy(number(element, 'data-physical-own'));
  }
  else if ((element = pick('data-physical-want'))) togglePhysicalWant(number(element, 'data-physical-want'));
  else if ((element = pick('data-physical-remove'))) removePhysicalCopy(number(element, 'data-physical-remove'));
  else if ((element = pick('data-physical-move'))) {
    addPhysicalCopy(number(element, 'data-physical-move')).then((added) => { if (added) closeFloatingWindow(); });
  } else if ((element = pick('data-physical-unwant'))) {
    removePhysicalWant(number(element, 'data-physical-unwant'));
  } else if (physicalCollection.open && target.closest?.('#physical-collection-page')) return handleChoiceSelectClick(event);
  else return false;
  event.preventDefault();
  return true;
}

// On the window, ahead of the gallery's own card menu.
window.addEventListener('contextmenu', showPhysicalCardMenu, true);
window.addEventListener('popstate', syncPhysicalCollectionPageWithAddress);
function startPhysicalCollectionFromAddress() {
  openPhysicalScannerFromAddress();
  syncPhysicalCollectionPageWithAddress();
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', startPhysicalCollectionFromAddress, { once: true });
else startPhysicalCollectionFromAddress();
