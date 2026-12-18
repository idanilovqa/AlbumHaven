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

function resolveSidebarSurface(view = {}) {
  if (typeof resolveViewSurface === 'function') {
    return resolveViewSurface(view);
  }
  const normalizedSurface = String(view?.surface?.active ?? '').trim().toLowerCase();
  if (normalizedSurface === 'home' || normalizedSurface === 'albums' || normalizedSurface === 'playlists') {
    return normalizedSurface;
  }
  return 'home';
}

function resolveSidebarArtistCount(view = {}, sidebarArtists = []) {
  const explicitArtistCount = Number(view?.artist_count);
  if (Number.isFinite(explicitArtistCount) && explicitArtistCount >= 0) {
    return explicitArtistCount;
  }
  return sidebarArtists.length;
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
let romanizedArtistNames = new Map();
let romanizedArtistLanguages = new Map();
// Bumped whenever either label map is replaced, so a drawn tree knows to redraw.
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

function setRomanizedArtistNames(names = {}, languages = {}) {
  romanizedArtistNames = new Map(Object.entries(names || {}).map(([name, latin]) => [String(name).trim(), String(latin || '').trim()]));
  romanizedArtistLanguages = new Map(Object.entries(languages || {}).map(([name, language]) => [String(name).trim(), String(language || '')]));
  artistDisplayLabelsVersion += 1;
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

// Same-name artists MusicBrainz splits per album (approved D2 batch 3, 3): the server names
// each group "Twin Name (Poland)" and lists its qualifier here, dimmed like a romanized name.
let splitArtistQualifiers = new Map();

function setSplitArtistQualifiers(qualifiers = {}) {
  splitArtistQualifiers = new Map(Object.entries(qualifiers || {}).map(([label, qualifier]) => [String(label).trim(), String(qualifier || '').trim()]));
  artistDisplayLabelsVersion += 1;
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

function buildSidebarHtml(view = {}, sidebarArtists = [], options = {}) {
  const activeSurface = resolveSidebarSurface(view);
  const showAllArtistsLink = Object.prototype.hasOwnProperty.call(options, 'showAllArtistsOverride')
    && options.showAllArtistsOverride !== null
    ? Boolean(options.showAllArtistsOverride)
    : view.show_all_artists_sidebar_link !== false;
  const selectedArtist = resolveSidebarSelectedArtist(view, options);
  const artistCount = resolveSidebarArtistCount(view, sidebarArtists);
  const allArtistsActive = Object.prototype.hasOwnProperty.call(options, 'allArtistsActiveOverride')
    ? Boolean(options.allArtistsActiveOverride)
    : Boolean(activeSurface === 'albums' && (view.all_artists_active || (!view.query && !selectedArtist)));
  const renderItem = window.NavigationTree.renderItem;
  const virtualWindow = options.virtualWindow?.virtualized
    ? options.virtualWindow
    : { virtualized: false, start: 0, end: sidebarArtists.length, before: 0, after: 0 };
  const visibleArtists = sidebarArtists.slice(virtualWindow.start, virtualWindow.end);
  let html = showAllArtistsLink ? renderItem({
    label: 'All artists', href: '/albums', key: 'all-artists', count: artistCount,
    selected: allArtistsActive, attributes: { 'data-nav': '1', 'data-sidebar-all-artists': '1' },
    disabled: !sidebarArtists.length && Boolean(String(view.query || '').trim()),
  }) + window.NavigationTree.renderSeparator({ label: 'Artists' }) : '';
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
  return html;
}

// The Series tree (approved mockups 2 and 4B, owner 2026-12-14: one "Series" heading): the artist tree's own items,
// the series directly under the panel's heading, then a separator (where NavigationTree draws one) and Featured In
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
  const series = rows(items.filter((item) => item.kind !== 'featured_in'));
  const featured = items.filter((item) => item.kind === 'featured_in');
  if (!featured.length) return series;
  const collapsed = collapsedGroups.featured_in === true;
  // The artist tree's own fold arrow, turned to show whether the group is open.
  const chevron = document.getElementById('artist-tree-fold-button')?.querySelector?.('svg')?.outerHTML || '';
  const label = 'Featured In';
  return series + (series && typeof tree.renderSeparator === 'function' ? tree.renderSeparator({ label }) : '')
    + tree.renderItem({
      label, key: 'series-group:featured_in', action: true, variant: 'panel', expanded: !collapsed,
      className: 'navigation-tree-group-heading', attributes: { 'data-series-tree-group': 'featured_in' },
      trailingHtml: chevron && `<span class="navigation-tree-group-heading__chevron">${chevron}</span>`,
    }) + (collapsed ? '' : rows(featured));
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
  const showAllArtistsLink = Object.prototype.hasOwnProperty.call(options, 'showAllArtistsOverride')
    && options.showAllArtistsOverride !== null
    ? (options.showAllArtistsOverride ? '1' : '0')
    : String(options.view?.show_all_artists_sidebar_link !== false ? '1' : '0');
  const virtualWindow = options.virtualWindow?.virtualized
    ? `${options.virtualWindow.start}:${options.virtualWindow.end}`
    : 'all';
  // An empty search answer shows "No match found", so whether a search is on is part of an empty tree's shape.
  const emptySearch = !sidebarArtists.length && String(options.view?.query || '').trim() ? '1' : '0';
  // The dimmed text (romanized names, split qualifiers) arrives apart from the list.
  return `${showAllArtistsLink}:${sidebarArtistGeneration(sidebarArtists)}:${artistDisplayLabelsVersion}:${excludedLatinLanguages()}:${virtualWindow}:${emptySearch}`;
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
