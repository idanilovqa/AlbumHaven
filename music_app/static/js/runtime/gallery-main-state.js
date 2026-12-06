const GALLERY_RELEASE_TYPES = ['studio', 'ep', 'live', 'demo', 'compilation', 'single'];
const GALLERY_RELEASE_TYPE_LABELS = Object.freeze({ studio: 'Studio', ep: 'EP', live: 'Live', demo: 'Demo', compilation: 'Compilation', single: 'Single' });
// Section titles for an artist's own releases when split albums are shown separately.
const GALLERY_RELEASE_TYPE_SECTION_TITLES = Object.freeze({ studio: 'Studio Albums', ep: 'EPs', live: 'Live Albums', demo: 'Demos', compilation: 'Compilations', single: 'Singles' });
// Split Albums switch positions, left to right.
const GALLERY_SPLIT_ALBUM_MODES = ['hide', 'separate', 'show'];
const GALLERY_SPLIT_ALBUM_LABELS = Object.freeze({ hide: 'Hide Split Albums', separate: 'Separate Split Albums', show: 'Show Split Albums' });

function normalizeGallerySplitAlbumsMode(value) {
  return GALLERY_SPLIT_ALBUM_MODES.includes(value) ? value : 'show';
}
const GALLERY_TRIAL_ARTIST_IMAGES = Object.freeze({
  'Neal Morse': 'https://commons.wikimedia.org/wiki/Special:Redirect/file/Neal_Morse2.jpg?width=480',
  'Devin Townsend': 'https://commons.wikimedia.org/wiki/Special:Redirect/file/Devin_Townsend_(cropped).jpg?width=480',
  'Ария': 'https://commons.wikimedia.org/wiki/Special:Redirect/file/Aria_2013.jpg?width=640',
  'The Flower Kings': 'https://commons.wikimedia.org/wiki/Special:Redirect/file/Flowerkings2004.jpg?width=640',
});

function createGalleryMainState(overrides = {}) {
  const galleryState = {
    sources: { main_library: true, new_arrivals: true, hoard: true, ...(overrides.sources || {}) },
    albumTypes: Array.isArray(overrides.albumTypes) ? overrides.albumTypes.slice() : ['studio', 'ep', 'compilation'],
    showFeaturedOn: overrides.showFeaturedOn !== false,
    splitAlbums: normalizeGallerySplitAlbumsMode(overrides.splitAlbums),
    view: normalizeGalleryView(overrides.view),
    familyArtists: Array.isArray(overrides.familyArtists) ? overrides.familyArtists.slice() : [],
  };
  if (overrides.familySelectionExplicit === true) galleryState.familySelectionExplicit = true;
  if (Array.isArray(overrides.familyArtistOrder)) galleryState.familyArtistOrder = overrides.familyArtistOrder.slice();
  return galleryState;
}

function resetGalleryMainStateForPrimaryArtist(current = {}) {
  return createGalleryMainState({ view: current.view, ...(typeof isMobileClient === 'function' && isMobileClient() ? { sources: current.sources } : {}) });
}

function normalizeGalleryView(value) {
  const normalized = String(value || '').trim().toLowerCase();
  if (normalized === 'no info' || normalized === 'covers') return 'covers';
  if (normalized === 'list' || normalized === 'rows') {
    return typeof window !== 'undefined' && Number(window.innerWidth) > 900 ? 'cards' : 'list';
  }
  return 'cards';
}

function reduceGalleryMainState(current, action = {}) {
  const next = createGalleryMainState(current || {});
  if (action.type === 'toggle-source' && Object.hasOwn(next.sources, action.source)) {
    next.sources[action.source] = !next.sources[action.source];
  } else if (action.type === 'show-all-sources') {
    next.sources = { main_library: true, new_arrivals: true, hoard: true };
  } else if (action.type === 'toggle-featured-on') {
    next.showFeaturedOn = !next.showFeaturedOn;
  } else if (action.type === 'set-split-albums') {
    next.splitAlbums = normalizeGallerySplitAlbumsMode(action.mode);
  } else if (action.type === 'set-view') {
    next.view = normalizeGalleryView(action.view);
  } else if (action.type === 'toggle-family-artist') {
    const artist = String(action.artist || '').trim();
    const availableArtists = Array.isArray(action.availableArtists)
      ? action.availableArtists.map((item) => String(item || '').trim()).filter((item, index, items) => item && items.indexOf(item) === index)
      : [];
    if (artist && availableArtists.length && next.familySelectionExplicit !== true && !next.familyArtists.length) {
      next.familyArtists = availableArtists.filter((item) => item !== artist);
      next.familySelectionExplicit = true;
    } else if (artist) {
      next.familyArtists = next.familyArtists.includes(artist)
        ? next.familyArtists.filter((item) => item !== artist)
        : [...next.familyArtists, artist];
      if (availableArtists.length) {
        next.familySelectionExplicit = true;
        if (availableArtists.every((item) => next.familyArtists.includes(item))) {
          next.familyArtists = [];
          delete next.familySelectionExplicit;
        }
      }
    }
  } else if (action.type === 'reorder-family-artist') {
    next.familyArtistOrder = reorderGalleryFamilyArtists(
      action.availableArtists || next.familyArtistOrder || [],
      action.artist,
      action.beforeArtist,
    );
  }
  return next;
}

function reorderGalleryFamilyArtists(artists = [], artist = '', beforeArtist = '') {
  const unique = artists.map((item) => String(item || '').trim())
    .filter((item, index, items) => item && items.indexOf(item) === index);
  const dragged = String(artist || '').trim();
  const target = String(beforeArtist || '').trim();
  if (!dragged || !target || dragged === target || !unique.includes(dragged) || !unique.includes(target)) return unique;
  const reordered = unique.filter((item) => item !== dragged);
  reordered.splice(reordered.indexOf(target), 0, dragged);
  return reordered;
}

function hasGalleryNonAlbumTracks(view = {}) {
  return Array.isArray(view.non_album_tracks) && view.non_album_tracks.length > 0;
}

function classifyGalleryReleaseType(album = {}) {
  const explicit = String(album.release_type || album.releaseType || '').trim().toLowerCase();
  const normalized = explicit === 'compilations' ? 'compilation' : explicit;
  if (album.is_compilation === true) return 'compilation';
  if (normalized === 'compilation') return 'compilation';
  return 'studio';
}

function isGallerySplitAlbum(album = {}) {
  return album.is_split_album === true
    || String(album.release_type || album.releaseType || '').trim().toLowerCase() === 'split';
}

function resolveGalleryAlbumSources(album = {}) {
  const allowed = new Set(['main_library', 'new_arrivals', 'hoard']);
  const provenance = Array.isArray(album.root_provenance?.categories)
    ? album.root_provenance.categories
    : [];
  const candidates = provenance.length
    ? provenance
    : [album.library_root_category || album.source || 'main_library'];
  const sources = candidates
    .map((value) => String(value || '').trim().toLowerCase())
    .filter((value, index, values) => allowed.has(value) && values.indexOf(value) === index);
  return sources.length ? sources : ['main_library'];
}

function filterGalleryModel({ groups = [], filterState = createGalleryMainState() } = {}) {
  const selectedArtists = new Set(filterState.familyArtists || []);
  const familySelectionExplicit = filterState.familySelectionExplicit === true || selectedArtists.size > 0;
  const selectedTypes = new Set(filterState.albumTypes || []);
  const filteredGroups = groups.flatMap((group) => {
    const artist = String(group.artist_display || group.artist || '').trim();
    if (familySelectionExplicit && !selectedArtists.has(artist)) return [];
    const albums = (Array.isArray(group.albums) ? group.albums : []).filter((album) => (
      resolveGalleryAlbumSources(album).some((source) => filterState.sources?.[source] !== false)
      && selectedTypes.has(classifyGalleryReleaseType(album))
      && (filterState.showFeaturedOn !== false || String(album.artist_relationship || '').trim().toLowerCase() !== 'featured')
      && (filterState.splitAlbums !== 'hide' || !isGallerySplitAlbum(album))
    ));
    return albums.length ? [{ ...group, albums }] : [];
  });
  return {
    groups: filteredGroups,
    totals: {
      artistCount: filteredGroups.length,
      albumCount: filteredGroups.reduce((total, group) => total + group.albums.length, 0),
    },
  };
}

function applyGalleryClientTransition({ state: current, action } = {}) {
  return reduceGalleryMainState(current, action);
}

function activeGallerySourceCategories(mainState) {
  return ['main_library', 'new_arrivals', 'hoard'].filter(source => mainState.sources?.[source] !== false);
}

// The address bar carries the Sources selection, so Back, Forward and reload return to it.
function gallerySourcesLocationHref(href, mainState) {
  const url = new URL(href);
  url.searchParams.delete('category');
  activeGallerySourceCategories(mainState).forEach((source) => url.searchParams.append('category', source));
  return url.href === new URL(href).href ? null : url.href;
}

// A chosen gallery view replaces the one the address names, which a reload would otherwise restore over it. An
// address naming none already reloads the saved choice.
function galleryDisplayLocationHref(href, view) {
  const url = new URL(href);
  if (!url.searchParams.has('gallery_display')) return null;
  if (view === 'cards') url.searchParams.delete('gallery_display');
  else url.searchParams.set('gallery_display', view);
  return url.href === new URL(href).href ? null : url.href;
}

// Owner (2026-11-29): New Arrivals alone, loaded and holding no album, says so.
function galleryEmptySourcesMessage({ mainState, view = {}, albumCount = 0, hydrationPending = false } = {}) {
  const active = activeGallerySourceCategories(mainState);
  if (!active.length) return 'Select at least one of the sources to see the Library';
  if (active.length !== 1 || active[0] !== 'new_arrivals' || albumCount > 0 || hydrationPending) return '';
  if (String(view.query || '').trim() || String(view.selected_artist || '').trim()) return '';
  const loaded = view.loaded_library_categories || view.visible_library_categories || [];
  return loaded.includes('new_arrivals') ? 'No new arrivals.' : '';
}

function gallerySourceScopesEqual(left = [], right = []) {
  return left.length === right.length && left.every(source => right.includes(source));
}

function gallerySourceScopeKey(categories = []) {
  return [...new Set(categories)].sort().join('|');
}

function withActiveGallerySources(view, mainState) {
  return mainState ? { ...view, gallery_scope: 'all', visible_library_categories: activeGallerySourceCategories(mainState) } : view;
}

// The device's source filter decides which sources a view request loads, so the server leaves
// artists without albums in them out of the tree and counts (owner, 2026-12-01). Null keeps the view's own.
function resolveRequestedGallerySources(view = {}, mainState = null) {
  if (!mainState) return null;
  const active = activeGallerySourceCategories(mainState);
  const viewSources = view.visible_library_categories?.length
    ? view.visible_library_categories : ['main_library', 'new_arrivals', 'hoard'];
  return gallerySourceScopesEqual(active, viewSources) ? null : active;
}

function resolveGallerySourceHydrationRequest({ currentCategories = [], nextState, action } = {}) {
  if (action?.type !== 'toggle-source' || !nextState?.sources?.[action.source]) return null;
  const available = new Set(Array.isArray(currentCategories) ? currentCategories : []);
  if (available.has(action.source)) return null;
  return ['main_library', 'new_arrivals', 'hoard'].filter((source) => nextState.sources[source] !== false);
}

function buildGallerySourceHydrationView({ currentView = {}, hydrationCategories = [] } = {}) {
  return {
    ...currentView,
    gallery_scope: 'all',
    visible_library_categories: Array.isArray(hydrationCategories) ? [...hydrationCategories] : [],
  };
}

// Preview biography paraphrased from https://en.wikipedia.org/wiki/Neal_Morse (2026-09-08).
const GALLERY_TRIAL_ARTIST_BIOGRAPHIES = Object.freeze({
  'Neal Morse': "Neal Morse is an American singer, songwriter and multi-instrumentalist whose work spans progressive rock and Christian music. Raised in California, he began learning piano as a child and later took up guitar. He formed Spock's Beard with his brother Alan in 1992; their debut album, The Light, appeared in 1995.\n\nIn 1999, Morse joined Mike Portnoy, Roine Stolt and Pete Trewavas to form Transatlantic. After leaving Spock's Beard in 2002, he developed a solo career centred on ambitious concept albums, including Testimony, which explored his religious conversion.\n\nHis collaborations also include Flying Colors and the Neal Morse Band. Alongside lengthy progressive compositions, his recordings range from singer-songwriter material to cover albums and musical retellings of biblical stories. His Morsefest concerts bring musicians and listeners together for performances of complete albums and other substantial works.",
});

function resolveGalleryArtistInfo(group = {}, artist = '') {
  const artistName = String(artist || '').trim() || 'This artist';
  const albumCount = Array.isArray(group.albums) ? group.albums.length : 0;
  const providedSummary = typeof group.artist_summary === 'string'
    ? group.artist_summary.trim()
    : (typeof group.summary === 'string' ? group.summary.trim() : '') || GALLERY_TRIAL_ARTIST_BIOGRAPHIES[artistName] || '';
  const rawImageUrl = String(group.artist_image_url || group.image_url || GALLERY_TRIAL_ARTIST_IMAGES[artistName] || '').trim();
  const rawWikipediaUrl = String(group.wikipedia_url || '').trim();
  const imageUrl = (/^\/(?!\/)/.test(rawImageUrl) || /^https:\/\//i.test(rawImageUrl)) ? rawImageUrl : '';
  const wikipediaUrl = /^https:\/\/(?:[a-z0-9-]+\.)*wikipedia\.org(?:\/|$)/i.test(rawWikipediaUrl)
    ? rawWikipediaUrl
    : '';
  return {
    summary: providedSummary || `${artistName} has ${albumCount} album${albumCount === 1 ? '' : 's'} in this Gallery view.`,
    imageUrl,
    wikipediaUrl,
    isLongBiography: providedSummary.length > 280,
  };
}

function reconcileGalleryMain(config = {}) {
  (config.changedGroupKeys || []).forEach((key) => config.replaceGroup?.(key));
  config.updateCounts?.(config.totals || { artistCount: 0, albumCount: 0 });
  return { galleryRoot: config.galleryRoot, activeSurface: config.activeSurface };
}

function resolveGalleryBarContext(config = {}) {
  const summaryContext = config.primaryArtist
    ? (config.hasFamily === false
      ? { kind: 'single-artist', artist: config.primaryArtist, albumCount: config.albumCount, artist_musicbrainz: config.artist_musicbrainz }
      : { kind: 'family', primaryArtist: config.primaryArtist, artistCount: config.artistCount, albumCount: config.albumCount })
    : { kind: 'gallery', artistCount: config.artistCount, albumCount: config.albumCount };
  if (summaryContext.kind === 'single-artist') return summaryContext;
  if (Number(config.scrollTop || 0) <= 12) {
    return summaryContext;
  }
  const threshold = Number(config.scrollTop || 0);
  const current = (config.groups || []).filter((group) => Number(group.labelBottom ?? group.top ?? 0) <= threshold).at(-1);
  return current
    ? { kind: 'artist', artist: current.artist, albumCount: current.albumCount, artist_musicbrainz: current.artist_musicbrainz }
    : summaryContext;
}

function resolveGallerySummaryTotals(view, mountedTotals, filterState, groups, sourceTotalsByScope = {}) {
  if (view.selected_artist) return mountedTotals;
  let rootTotals = mountedTotals;
  if (Array.isArray(groups)) {
    const keys = new Set();
    let unkeyedCount = 0;
    groups.forEach(group => (group.albums || []).forEach(album => {
      const key = String(album.key || '').trim();
      if (key) keys.add(key);
      else unkeyedCount += 1;
    }));
    rootTotals = { ...mountedTotals, albumCount: keys.size + unkeyedCount };
  }
  if (view.query) return rootTotals;
  // Counting mounted albums is exact only for a complete view that holds every chosen
  // source; otherwise the true totals arrive with the source request.
  const loadedSources = view.loaded_library_categories || view.visible_library_categories || ['main_library', 'new_arrivals', 'hoard'];
  const activeSources = filterState ? activeGallerySourceCategories(filterState) : [];
  const hasNonSourceFilters = Boolean(filterState && (
    filterState.familySelectionExplicit || filterState.familyArtists?.length
    || filterState.albumTypes?.length !== 3
    || !filterState.albumTypes.includes('studio') || !filterState.albumTypes.includes('ep') || !filterState.albumTypes.includes('compilation')
    || filterState.showFeaturedOn === false
    || filterState.splitAlbums === 'hide'
  ));
  if (!hasNonSourceFilters && activeSources.length
    && !gallerySourceScopesEqual(activeSources, loadedSources)) {
    const cached = sourceTotalsByScope[gallerySourceScopeKey(activeSources)];
    return cached || rootTotals;
  }
  if (filterState && (hasNonSourceFilters
    || !gallerySourceScopesEqual(activeGallerySourceCategories(filterState),
      view.loaded_library_categories || view.visible_library_categories || ['main_library', 'new_arrivals', 'hoard'])
  )) return rootTotals;
  return {
    artistCount: Number.isFinite(Number(view.artist_count)) ? Number(view.artist_count) : rootTotals.artistCount,
    albumCount: Number.isFinite(Number(view.album_count)) ? Number(view.album_count) : rootTotals.albumCount,
  };
}
