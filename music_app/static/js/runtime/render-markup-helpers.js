function resolveSidebarArtists(view = {}, sidebarArtistsOverride = null) {
  // Every source off leaves no artist with albums to list; a request cannot scope to no source.
  const mainState = typeof activeGallerySourceCategories === 'function' ? state.gallery?.mainState : null;
  if (mainState && !activeGallerySourceCategories(mainState).length) return [];
  const override = Array.isArray(sidebarArtistsOverride) ? sidebarArtistsOverride : null;
  if (override && override.length) {
    return override;
  }
  if (Array.isArray(view.artists_sidebar) && view.artists_sidebar.length) {
    return view.artists_sidebar;
  }
  const groupedArtists = Array.isArray(view.artist_groups) && view.artist_groups.length
    ? view.artist_groups
    : (Array.isArray(view.primary_artist_groups) ? view.primary_artist_groups : []);
  return groupedArtists.map((group) => ({
    artist: group.artist,
    artist_display: group.artist_display || group.artist,
    count: group.albums.length,
  }));
}

function resolveSidebarSelectedArtist(view = {}, options = {}) {
  const hasSelectedArtistOverride = Object.prototype.hasOwnProperty.call(options, 'selectedArtistOverride');
  const selectedArtistOverride = hasSelectedArtistOverride
    ? String(options.selectedArtistOverride || '').trim()
    : '';
  if (hasSelectedArtistOverride) {
    return selectedArtistOverride;
  }
  const selectedArtist = String(view.selected_artist || '').trim();
  if (selectedArtist) {
    return selectedArtist;
  }
  const query = String(view.query || '').trim();
  if (!query) {
    return '';
  }
  const primaryGroups = Array.isArray(view.primary_artist_groups) ? view.primary_artist_groups : [];
  if (primaryGroups.length === 1) {
    return String(primaryGroups[0]?.artist || primaryGroups[0]?.artist_display || '').trim();
  }
  return '';
}

function resolveSidebarArtistCount(view = {}, sidebarArtists = []) {
  const explicitArtistCount = Number(view?.artist_count);
  if (Number.isFinite(explicitArtistCount) && explicitArtistCount >= 0) {
    return explicitArtistCount;
  }
  return sidebarArtists.length;
}

// The tree a sidebar shows: the root tree is held a window at a time (artists_sidebar_start, 0374) of its
// artist_count; any other list (a search's matches, an override) is whole.
function resolveSidebarArtistList(view = {}, sidebarArtists = []) {
  if (!Array.isArray(sidebarArtists)) return sidebarArtists;
  const start = view?.artists_sidebar_start;
  const windowed = sidebarArtists === view?.artists_sidebar && Number.isSafeInteger(start) && start >= 0;
  return window.NavigationTree.windowedList(
    sidebarArtists,
    windowed ? start : 0,
    windowed ? resolveSidebarArtistCount(view, sidebarArtists) : sidebarArtists.length,
  );
}

const SIDEBAR_VIRTUALIZATION_THRESHOLD = 200;
const SIDEBAR_VIRTUAL_WINDOW_SIZE = 160;
const SIDEBAR_VIRTUAL_OVERSCAN = 40;
const SIDEBAR_VIRTUAL_ROW_EXTENT = 47;

function getSidebarVirtualSpacerHeight(rowCount) {
  return Math.max(0, rowCount * SIDEBAR_VIRTUAL_ROW_EXTENT - 6);
}

function resolveSidebarVirtualWindow(sidebarArtists = [], options = {}) {
  const total = sidebarArtists.length;
  if (total <= SIDEBAR_VIRTUALIZATION_THRESHOLD) {
    return { virtualized: false, start: 0, end: total, before: 0, after: 0 };
  }
  const maxStart = Math.max(0, total - SIDEBAR_VIRTUAL_WINDOW_SIZE);
  const scrollTop = Math.max(0, Number(options.scrollTop) || 0);
  const visibleStart = Math.floor(scrollTop / SIDEBAR_VIRTUAL_ROW_EXTENT);
  const visibleCount = Math.max(
    1,
    Math.ceil((Number(options.viewportHeight) || SIDEBAR_VIRTUAL_ROW_EXTENT) / SIDEBAR_VIRTUAL_ROW_EXTENT),
  );
  const previousWindow = options.previousWindow;
  const retainedMargin = Math.floor(SIDEBAR_VIRTUAL_OVERSCAN / 2);
  if (
    !options.forceSelected
    && previousWindow?.virtualized
    && (previousWindow.start === 0 || visibleStart >= previousWindow.start + retainedMargin)
    && (
      previousWindow.end === total
      || visibleStart + visibleCount <= previousWindow.end - retainedMargin
    )
  ) {
    return {
      virtualized: true,
      start: previousWindow.start,
      end: previousWindow.end,
      before: getSidebarVirtualSpacerHeight(previousWindow.start),
      after: getSidebarVirtualSpacerHeight(total - previousWindow.end),
    };
  }
  let start = Math.max(
    0,
    visibleStart - SIDEBAR_VIRTUAL_OVERSCAN,
  );
  const selectedArtist = String(options.selectedArtist || '').trim();
  if (options.forceSelected && selectedArtist) {
    const selectedIndex = sidebarArtists.findIndex(item => String(item?.artist || '') === selectedArtist);
    if (selectedIndex >= 0) {
      start = selectedIndex - Math.floor(SIDEBAR_VIRTUAL_WINDOW_SIZE / 2);
    }
  }
  start = Math.min(maxStart, Math.max(0, start));
  const end = Math.min(total, start + SIDEBAR_VIRTUAL_WINDOW_SIZE);
  return {
    virtualized: true,
    start,
    end,
    before: getSidebarVirtualSpacerHeight(start),
    after: getSidebarVirtualSpacerHeight(total - end),
  };
}

// Romanized artist names (J3): the Latin form MusicBrainz gives an
// original-script name, shown in parentheses beside it. Display only.
const romanizedArtistNames = new Map();
const romanizedArtistLanguages = new Map();
// Same-name artists MusicBrainz splits per album: the server names each group "Twin Name (Poland)" and its
// qualifier here, dimmed like a romanized name.
const splitArtistQualifiers = new Map();
// Bumped whenever a label changes, so a drawn tree knows to redraw.
let artistDisplayLabelsVersion = 0;

// Settings "Exclude languages" (D2 row 21): applyTheme lists the excluded languages on the root.
function excludedLatinLanguages() {
  return String(document?.documentElement?.getAttribute?.('data-excluded-latin-languages') || '');
}

// Whether a Latin form from this language shows; a form with no language always does.
function latinFormShown(language) {
  const code = String(language || '').trim();
  return !code || !excludedLatinLanguages().split(' ').includes(code);
}

// Every response that names artists carries the labels of those artists (artist_labels), so each one adds to
// the labels known here; an empty label drops the one an artist had.
function applyArtistLabels(labels) {
  let changed = false;
  for (const [known, received] of [
    [romanizedArtistNames, labels?.names],
    [romanizedArtistLanguages, labels?.languages],
    [splitArtistQualifiers, labels?.split_artists],
  ]) {
    for (const [name, value] of Object.entries(received || {})) {
      const text = String(value || '').trim();
      if ((known.get(name) || '') === text) continue;
      if (text) known.set(name, text);
      else known.delete(name);
      changed = true;
    }
  }
  if (changed) artistDisplayLabelsVersion += 1;
}

// "Yoake" for "夜明け" (hover text); empty for every other name and for an excluded language.
function romanizedArtistName(name) {
  const key = String(name || '').trim();
  const latin = romanizedArtistNames.get(key) || '';
  return latin && latinFormShown(romanizedArtistLanguages.get(key)) ? latin : '';
}

// "(Yoake)" for "夜明け" (visible text); empty for every other name.
function romanizedArtistLabel(name) {
  const latin = romanizedArtistName(name);
  return latin ? `(${latin})` : '';
}

// The one way an artist name is drawn: { name: 'Twin Name', qualifier: '(Poland)', secondary:
// the dimmed text after the name } for a split group label, which ends in " (qualifier)";
// any other name is drawn whole, with its romanized form (if any) as the dimmed text.
function artistDisplayParts(artist) {
  const label = String(artist ?? '');
  const qualifier = splitArtistQualifiers.get(label.trim());
  if (!qualifier) return { name: label, qualifier: '', secondary: romanizedArtistLabel(label) };
  const name = label.trim().slice(0, -(qualifier.length + 3));
  return { name, qualifier: `(${qualifier})`, secondary: [romanizedArtistLabel(name), `(${qualifier})`].filter(Boolean).join(' ') };
}

// The tree's leading All artists row, or null when the tree shows none.
function resolveSidebarAllArtistsRow(view = {}, sidebarArtists = [], options = {}) {
  const showAllArtistsLink = Object.prototype.hasOwnProperty.call(options, 'showAllArtistsOverride')
    && options.showAllArtistsOverride !== null
    ? Boolean(options.showAllArtistsOverride)
    : view.show_all_artists_sidebar_link !== false;
  if (!showAllArtistsLink) return null;
  return {
    count: resolveSidebarArtistCount(view, sidebarArtists),
    selected: Object.prototype.hasOwnProperty.call(options, 'allArtistsActiveOverride')
      ? Boolean(options.allArtistsActiveOverride)
      : !resolveSidebarSelectedArtist(view, options) && isAllArtistsViewShown(view),
    disabled: !sidebarArtists.length && Boolean(String(view.query || '').trim()),
  };
}

function buildSidebarHtml(view = {}, sidebarArtists = [], options = {}) {
  const allArtists = resolveSidebarAllArtistsRow(view, sidebarArtists, options);
  return (allArtists ? window.NavigationTree.renderItem({
    label: 'All artists', href: '/albums', key: 'all-artists', count: allArtists.count,
    selected: allArtists.selected, attributes: { 'data-nav': '1', 'data-sidebar-all-artists': '1' },
    disabled: allArtists.disabled,
  }) + window.NavigationTree.renderSeparator({ label: 'Artists' }) : '') + buildSidebarArtistRowsHtml(view, sidebarArtists, options);
}

// A focused row leaves the tree before its rows are replaced, while the list still has its full height. Removed
// with focus, the row's blur and focusout ran with the list part-emptied, and a layout read there let the browser
// clamp the tree's scroll to 0; which read did it in the page is not known (FTC-GALLERY-NAV-052). renderSidebar
// puts focus back on the same artist (restoreSidebarFocus).
function releaseReplacedSidebarFocus(container, kept = null) {
  const focused = container.ownerDocument?.activeElement;
  if (focused && focused !== kept && container.contains(focused) && !kept?.contains(focused)) focused.blur();
}

// A press on a tree row keeps the rows it is on. Rows replaced between the press and its release leave the
// browser's click without a row, and the click does nothing (FTC-SEARCH-NAV-031). A rebuild asked for during the
// press is drawn once it has ended. Only a rebuild of the rows waits: a selection or count update keeps them, and
// with no row pressed nothing here changes a render.
function sidebarRowsHeldForPress(container) {
  if (!container?.albumHavenSidebarRowPressed) return false;
  container.albumHavenSidebarRowsHeld = true;
  return true;
}

function endSidebarRowPress(container) {
  container.albumHavenSidebarRowPressed = false;
  if (!container.albumHavenSidebarRowsHeld) return;
  container.albumHavenSidebarRowsHeld = false;
  // The release's click is dispatched in the same step as the release, so the rows are drawn in a later one.
  scheduleBrowserTimeout(() => container.albumHavenSidebarRedraw(), 0);
}

// `redraw` (the render's own option) draws the tree from its owner's current list. A press ends at its release
// or when the browser cancels it (a scroll or a drag takes the pointer), read while the event goes down the
// document so that no handler can hide it, and when the window loses focus. A release anywhere ends it, so a
// held rebuild cannot outlast the next one.
function ensureSidebarRowPressListeners(container, redraw) {
  const page = container?.ownerDocument;
  if (!page?.defaultView) return;
  container.albumHavenSidebarRedraw = redraw;
  if (container.albumHavenSidebarRowPressBound) return;
  container.albumHavenSidebarRowPressBound = true;
  container.addEventListener('pointerdown', (event) => {
    if (event.target?.closest?.('.artist-link')) container.albumHavenSidebarRowPressed = true;
  });
  page.addEventListener('pointerup', () => endSidebarRowPress(container), true);
  page.addEventListener('pointercancel', () => endSidebarRowPress(container), true);
  page.defaultView.addEventListener('blur', () => endSidebarRowPress(container));
}

// Puts the tree's markup in `container`. A tree that already leads with All artists keeps that row and its
// separator, updated in place, and replaces only the rows under them: a window scroll or a newly arrived list
// never swaps the row out from under a pointer or keyboard on it (FTC-GALLERY-STARTUP-005Q's Home click).
// Returns false, with nothing drawn, while a pressed row holds the rows (sidebarRowsHeldForPress).
function renderSidebarListMarkup(container, view = {}, sidebarArtists = [], options = {}) {
  if (typeof options.redraw === 'function') ensureSidebarRowPressListeners(container, options.redraw);
  if (sidebarRowsHeldForPress(container)) return false;
  const allArtists = resolveSidebarAllArtistsRow(view, sidebarArtists, options);
  const mounted = container.firstElementChild;
  const separator = mounted?.nextElementSibling;
  if (!allArtists
    || !mounted?.matches?.('[data-sidebar-all-artists="1"]')
    || !separator?.matches?.('.navigation-tree-separator')
    || (mounted.getAttribute('aria-disabled') === 'true') !== allArtists.disabled) {
    const markup = buildSidebarHtml(view, sidebarArtists, options);
    releaseReplacedSidebarFocus(container);
    container.innerHTML = markup;
    return true;
  }
  window.NavigationTree.updateItem(mounted, { count: allArtists.count });
  window.NavigationTree.setItemSelected(mounted, allArtists.selected);
  // The rows and their spacers are parsed first and replace the old ones in one step: no script runs between
  // the removal and the insertion, so nothing reads the list while it is shorter.
  const rows = container.ownerDocument.createRange();
  rows.setStartAfter(separator);
  rows.setEnd(container, container.childNodes.length);
  const fresh = rows.createContextualFragment(buildSidebarArtistRowsHtml(view, sidebarArtists, options));
  releaseReplacedSidebarFocus(container, mounted);
  rows.deleteContents();
  rows.insertNode(fresh);
  return true;
}

function buildSidebarArtistRowsHtml(view = {}, sidebarArtists = [], options = {}) {
  const selectedArtist = resolveSidebarSelectedArtist(view, options);
  const artistList = resolveSidebarArtistList({}, sidebarArtists);
  const renderItem = window.NavigationTree.renderItem;
  const requestedWindow = options.virtualWindow?.virtualized
    ? options.virtualWindow
    : { virtualized: false, start: 0, end: artistList.length, before: 0, after: 0 };
  // Only the rows the window holds; the spacers stand for the rest until their window arrives.
  const heldStart = Math.min(Math.max(requestedWindow.start, artistList.start), artistList.end);
  const heldEnd = Math.max(heldStart, Math.min(requestedWindow.end, artistList.end));
  const virtualWindow = requestedWindow.virtualized
    ? {
      ...requestedWindow,
      start: heldStart,
      end: heldEnd,
      before: getSidebarVirtualSpacerHeight(heldStart),
      after: getSidebarVirtualSpacerHeight(artistList.length - heldEnd),
    }
    : requestedWindow;
  const visibleArtists = artistList.slice(virtualWindow.start, virtualWindow.end).filter(Boolean);
  let html = '';
  if (!sidebarArtists.length && String(view.query || '').trim()) {
    html += window.NavigationTree.renderEmpty({ text: 'No match found' });
  }
  if (virtualWindow.virtualized && virtualWindow.before > 0) {
    html += `<div class="sidebar-virtual-spacer" data-sidebar-virtual-spacer="before" aria-hidden="true" style="height:${virtualWindow.before}px"></div>`;
  }
  html += visibleArtists.map((item, offset) => renderItem({
    label: artistDisplayParts(item.artist_display || item.artist).name,
    secondaryLabel: artistDisplayParts(item.artist_display || item.artist).secondary, key: 'artist:' + item.artist,
    count: item.count, selected: item.artist === selectedArtist,
    href: buildUrl({
      ...view,
      selected_artist: item.artist,
      all_artists_active: Boolean(view.query) ? Boolean(view.all_artists_active) : false,
    }),
    attributes: {
      'data-nav': '1',
      'data-sidebar-artist': item.artist,
      ...(virtualWindow.virtualized
        ? { 'data-sidebar-virtual-index': virtualWindow.start + offset }
        : {}),
    },
  })).join('');
  if (virtualWindow.virtualized && virtualWindow.after > 0) {
    html += `<div class="sidebar-virtual-spacer" data-sidebar-virtual-spacer="after" aria-hidden="true" style="height:${virtualWindow.after}px"></div>`;
  }
  if (options.treeBuilding) html += window.NavigationTree.renderSkeleton();
  return html;
}

// The Series tree (one "Series" heading): the artist tree's own items,
// the series under their "Series" subsection heading, then a separator (where NavigationTree draws one) and Featured In
// under a collapsible heading made from the same item and never selected.
// The tree is the Series mode's own read for every gallery, a series gallery included (null until it is read).
function resolveSeriesTreeItems() {
  return Array.isArray(state.ui?.seriesTree) ? state.ui.seriesTree : null;
}

function buildSeriesSidebarHtml(view = {}, collapsedGroups = state.ui?.seriesTreeCollapsedGroups || {}) {
  const tree = window.NavigationTree;
  const items = resolveSeriesTreeItems();
  if (items === null) {
    const indexing = state.ui?.seriesTreeIndexing;
    const status = indexing?.total
      ? `Preparing Series: ${Number(indexing.done).toLocaleString('en-US')} of ${Number(indexing.total).toLocaleString('en-US')} albums`
      : (indexing ? 'Preparing Series…' : '');
    return tree.renderSkeleton?.({ count: 4, status }) || '';
  }
  const selected = String(view.selected_series || '');
  const browse = { surface_request: 'albums', visible_library_categories: view.visible_library_categories };
  const rows = (members) => members.map((item) => tree.renderItem({
    label: item.name, href: buildUrl({ ...browse, selected_series: item.mbid }), key: `series:${item.mbid}`,
    count: item.count, selected: item.mbid === selected,
    attributes: { 'data-nav': '1', 'data-sidebar-series': item.mbid },
  })).join('');
  // The artist tree's own fold arrow, turned to show whether the group is open.
  const chevron = document.getElementById('artist-tree-fold-button')?.querySelector?.('svg')?.outerHTML || '';
  // One subsection: its heading (a fold button, with no count) and, while open, its rows; nothing for no members.
  const group = (kind, label, members) => {
    if (!members.length) return '';
    const collapsed = collapsedGroups[kind] === true;
    return tree.renderItem({
      label, key: `series-group:${kind}`, action: true, variant: 'panel', expanded: !collapsed,
      className: 'navigation-tree-group-heading', attributes: { 'data-series-tree-group': kind },
      trailingHtml: chevron && `<span class="navigation-tree-group-heading__chevron">${chevron}</span>`,
    }) + (collapsed ? '' : rows(members));
  };
  const series = group('series', 'Series', items.filter((item) => item.kind !== 'featured_in'));
  const featured = group('featured_in', 'Featured In', items.filter((item) => item.kind === 'featured_in'));
  const separator = series && featured && typeof tree.renderSeparator === 'function'
    ? tree.renderSeparator({ label: 'Featured In' }) : '';
  return series + separator + featured;
}

// Sidebar artist lists are replaced, never edited in place, so each list's
// content is read once and named by a short generation that window scrolls
// reuse instead of rescanning or comparing every artist. A replacement list
// with the same content keeps its generation, so it re-renders nothing.
const sidebarArtistGenerations = new WeakMap();
let lastSidebarArtistContent = null;
let lastSidebarArtistGeneration = 0;
function sidebarArtistGeneration(sidebarArtists) {
  let generation = sidebarArtistGenerations.get(sidebarArtists);
  if (generation === undefined) {
    const content = sidebarArtists.map((item) => [
      String(item?.artist || ''),
      String(item?.artist_display || item?.artist || ''),
      String(item?.count ?? ''),
    ].join('\u001f')).join('\u001e');
    if (content !== lastSidebarArtistContent) {
      lastSidebarArtistContent = content;
      lastSidebarArtistGeneration += 1;
    }
    generation = lastSidebarArtistGeneration;
    sidebarArtistGenerations.set(sidebarArtists, generation);
  }
  return generation;
}

function buildSidebarStructureSignature(sidebarArtists = [], options = {}) {
  const artistList = resolveSidebarArtistList({}, sidebarArtists);
  const showAllArtistsLink = Object.prototype.hasOwnProperty.call(options, 'showAllArtistsOverride')
    && options.showAllArtistsOverride !== null
    ? (options.showAllArtistsOverride ? '1' : '0')
    : String(options.view?.show_all_artists_sidebar_link !== false ? '1' : '0');
  const virtualWindow = options.virtualWindow?.virtualized
    ? `${options.virtualWindow.start}:${options.virtualWindow.end}`
    : 'all';
  // An empty search answer shows "No match found", so whether a search is on is part of an empty tree's shape.
  const emptySearch = !artistList.length && String(options.view?.query || '').trim() ? '1' : '0';
  // The dimmed text (romanized names, split qualifiers) arrives apart from the list.
  return `${showAllArtistsLink}:${sidebarArtistGeneration(artistList.rows)}:${artistList.start}:${artistList.length}:${artistDisplayLabelsVersion}:${excludedLatinLanguages()}:${virtualWindow}:${emptySearch}:${options.treeBuilding ? '1' : '0'}`;
}

function applySidebarSelectionMarkup(container, options = {}) {
  if (!container || typeof container.querySelectorAll !== 'function' || typeof container.querySelector !== 'function') return;
  const selectedArtist = resolveSidebarSelectedArtist(options.view || {}, options);
  const allArtistsActive = Boolean(
    Object.prototype.hasOwnProperty.call(options, 'allArtistsActiveOverride')
      ? options.allArtistsActiveOverride
      : false
  );
  container.querySelectorAll('.artist-link[data-sidebar-artist]').forEach((link) => {
    if (!(link instanceof HTMLElement)) return;
    const isActive = String(link.getAttribute('data-sidebar-artist') || '') === selectedArtist;
    window.NavigationTree.setItemSelected(link, isActive);
  });
  const allArtistsLink = container.querySelector('.artist-link[data-sidebar-all-artists="1"]');
  if (allArtistsLink instanceof HTMLElement) {
    window.NavigationTree.setItemSelected(allArtistsLink, allArtistsActive);
  }
}

function buildRelatedMarkup(view = {}) {
  const related = Array.isArray(view.related_artists) ? view.related_artists : [];
  const activeRelatedArtists = new Set(Array.isArray(view.related_filter_artists) ? view.related_filter_artists : []);
  const familyFilters = Array.isArray(view.artist_family_filters) ? view.artist_family_filters : [];
  const familyGroups = Array.isArray(view.family_artist_groups) ? view.family_artist_groups : [];
  const primaryArtist = String(view.selected_artist || '').trim();
  const primaryChip = primaryArtist
    ? `<a class="related-chip is-primary${view.primary_filter_active ? ' active' : ''}" href="#" data-nav="1" data-related-primary="1" aria-current="${view.primary_filter_active ? 'true' : 'false'}">${escapeHtml(primaryArtist)}</a>`
    : '';
  return `${primaryChip}${related.map((artist) => {
    const isActive = activeRelatedArtists.has(artist);
    const familyFilter = familyFilters.find((filter) => (
      String(filter?.display_name || '').trim() === artist
      || (Array.isArray(filter?.variation_names)
        && filter.variation_names.some((variation) => String(variation || '').trim() === artist))
    ));
    const familyTagRef = String(familyFilter?.family_tag_ref || '').trim();
    const tagMatchedGroup = familyTagRef
      ? familyGroups.find((group) => String(group?.family_tag_ref || '').trim() === familyTagRef)
      : null;
    const membershipMatchedGroups = tagMatchedGroup ? [] : familyGroups.filter((group) => (
      (Array.isArray(group?.albums) ? group.albums : []).some((album) => (
        Array.isArray(album?.artists)
        && album.artists.some((albumArtist) => String(albumArtist || '').trim() === artist)
      ))
    ));
    const creditedGroup = tagMatchedGroup
      || (membershipMatchedGroups.length === 1 ? membershipMatchedGroups[0] : null);
    const displayArtist = String(
      creditedGroup?.artist_display || creditedGroup?.artist || artist
    ).trim() || artist;
    return `<a class="related-chip${isActive ? ' active' : ''}" href="#" data-nav="1" data-related-artist="${escapeHtml(artist)}">${escapeHtml(displayArtist)}</a>`;
  }).join('')}`;
}
