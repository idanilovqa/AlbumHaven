function appendSearchFilterParams(params, searchFilters) {
  const filters = searchFilters && typeof searchFilters === 'object' ? searchFilters : {};
  const appendRepeated = (key, values) => {
    (Array.isArray(values) ? values : [])
      .map((value) => String(value || '').trim())
      .filter(Boolean)
      .forEach((value) => params.append(key, value));
  };
  appendRepeated('genre', filters.genre);
  appendRepeated('mood', filters.mood);
  appendRepeated('style', filters.style);
  const duration = filters.duration && typeof filters.duration === 'object' ? filters.duration : {};
  const hasMinSeconds = duration.min_seconds !== null && duration.min_seconds !== undefined && duration.min_seconds !== '';
  const hasMaxSeconds = duration.max_seconds !== null && duration.max_seconds !== undefined && duration.max_seconds !== '';
  const minSeconds = hasMinSeconds ? Number(duration.min_seconds) : Number.NaN;
  const maxSeconds = hasMaxSeconds ? Number(duration.max_seconds) : Number.NaN;
  if (Number.isInteger(minSeconds) && minSeconds >= 0) {
    params.set('duration_min', String(minSeconds));
  }
  if (Number.isInteger(maxSeconds) && maxSeconds >= 0) {
    params.set('duration_max', String(maxSeconds));
  }
}

function parseSearchFiltersFromUrlState(searchParams) {
  const parseOptionalInt = (key) => {
    const rawValue = String(searchParams.get(key) || '').trim();
    if (!rawValue) return null;
    const normalized = Number(rawValue);
    return Number.isInteger(normalized) && normalized >= 0 ? normalized : null;
  };
  return {
    genre: searchParams.getAll('genre'),
    mood: searchParams.getAll('mood'),
    style: searchParams.getAll('style'),
    duration: {
      min_seconds: parseOptionalInt('duration_min'),
      max_seconds: parseOptionalInt('duration_max'),
    },
  };
}

function normalizeGalleryDisplayMode(value) {
  const normalized = String(value || '').trim().toLowerCase();
  return normalized === 'covers' || normalized === 'list' ? normalized : 'cards';
}

function normalizeSelectedArtistFamilyDisplayMode(value) {
  return String(value || '').trim().toLowerCase() === 'chronological' ? 'chronological' : 'grouped';
}

function resolveSelectedArtistFamilyDisplayMode(view = {}) {
  return normalizeSelectedArtistFamilyDisplayMode(
    view.selected_artist_family_display_mode ?? view.artist_page?.family_display_mode,
  );
}

function normalizeGalleryScalePercent(value) {
  if (value === null || value === undefined || value === '') {
    return 100;
  }
  const normalized = Number(value);
  return Number.isInteger(normalized) && normalized > 0 ? normalized : 100;
}

function resolveViewSurface(view = {}) {
  const normalizedSurface = String(
    view?.surface?.active
      ?? view?.surface_request
      ?? '',
  ).trim().toLowerCase();
  const selectedArtist = String(view.selected_artist || '').trim();
  const query = String(view.query || '').trim();
  const allArtistsActive = Boolean(view.all_artists_active);
  if (normalizedSurface === 'playlists') {
    return 'playlists';
  }
  if (normalizedSurface === 'home') {
    if (!selectedArtist && !query && !allArtistsActive) {
      return 'home';
    }
    return 'albums';
  }
  if (normalizedSurface === 'albums') {
    return normalizedSurface;
  }
  if (selectedArtist || query || allArtistsActive) {
    return 'albums';
  }
  return 'home';
}

function resolvePlaylistId(view = {}) {
  const playlistId = String(
    view?.playlist_detail?.playlist_id
      ?? view?.playlist_sidebar?.active_playlist_id
      ?? view?.playlist_id
      ?? '',
  ).trim();
  return playlistId;
}

function appendPlaylistStateParams(params, view, resolvedSurface) {
  if (resolvedSurface !== 'playlists') return;
  const playlistId = resolvePlaylistId(view);
  if (playlistId) {
    params.set('playlist_id', playlistId);
  }
}

// An Album Top's gallery belongs to unsearched, artist-less browsing.
function resolveViewAlbumTop(view = {}) {
  return view.query || view.selected_artist || view.all_artists_active ? '' : String(view.selected_album_top || '').trim();
}

// The Album Top's Rated or Not rated filter ('1', '0' or none): asked for by an address, or the one its page was read with.
function resolveViewAlbumTopRated(view = {}) {
  return String(view.album_top_rated ?? view.album_top?.rated ?? '');
}

function appendAlbumTopParams(params, view) {
  params.set('album_top', resolveViewAlbumTop(view));
  if (resolveViewAlbumTopRated(view)) params.set('rated', resolveViewAlbumTopRated(view));
}

// The Series view (MusicBrainz Delivery 2, S6) belongs to unsearched, artist-less browsing.
function resolveViewSeries(view = {}) {
  return view.query || view.selected_artist ? '' : String(view.selected_series || '').trim();
}

// Where the loaded albums of the series on screen end, once it has loaded more than its first page: read again in
// place (an edit, a scan, the way back from an album's page), nothing on screen goes away.
function resolveLoadedSeriesEnd(series) {
  const shown = (typeof state === 'undefined' ? null : state?.view) || {};
  const page = shown.gallery_page;
  const loaded = (shown.artist_groups || []).reduce((total, group) => total + (group.albums || []).length, 0);
  return page?.end_cursor && resolveViewSeries(shown) === series && loaded > Number(page.page_size || 0) ? page.end_cursor : '';
}

// Whether the gallery shown is All artists: the albums surface with no search, artist, series or Album Top of its
// own. The Artists tree marks its All artists row only then, never as a default for another tree's view.
function isAllArtistsViewShown(view = {}) {
  return resolveViewSurface(view) === 'albums' && !resolveViewSeries(view) && !resolveViewAlbumTop(view)
    && Boolean(view.all_artists_active || (!String(view.query || '').trim() && !String(view.selected_artist || '').trim()));
}

function buildUrl(view) {
  const params = new URLSearchParams();
  const resolvedSurface = resolveViewSurface(view);
  if (resolvedSurface === 'home') {
    return '/';
  }
  if (resolvedSurface === 'playlists') {
    params.set('surface', resolvedSurface);
  }
  appendPlaylistStateParams(params, view, resolvedSurface);
  if (view.query) params.set('q', view.query);
  if (view.selected_artist) params.set('artist', view.selected_artist);
  if (view.all_artists_active) params.set('all_artists', '1');
  if (resolveViewAlbumTop(view)) appendAlbumTopParams(params, view);
  if (resolveViewSeries(view)) params.set('series', resolveViewSeries(view));
  if (view.gallery_scope) params.set('gallery_scope', view.gallery_scope);
  const galleryDisplayMode = normalizeGalleryDisplayMode(view.gallery_display_mode);
  if (galleryDisplayMode !== 'cards') params.set('gallery_display', galleryDisplayMode);
  const selectedArtistFamilyDisplayMode = resolveSelectedArtistFamilyDisplayMode(view);
  if (view.selected_artist && selectedArtistFamilyDisplayMode !== 'grouped') {
    params.set('family_display', selectedArtistFamilyDisplayMode);
  }
  const galleryScalePercent = normalizeGalleryScalePercent(view.gallery_scale_percent);
  if (galleryScalePercent !== 100) params.set('gallery_scale_percent', String(galleryScalePercent));
  (view.visible_library_categories || []).forEach((category) => {
    if (category) params.append('category', category);
  });
  (view.related_filter_artists || []).forEach((artist) => {
    if (artist) params.append('related_artist', artist);
  });
  if (view.primary_filter_active) params.set('primary_filter', '1');
  appendSearchFilterParams(params, view.search_filters);
  const qs = params.toString();
  const pathname = resolvedSurface === 'albums' ? '/albums' : '/';
  return `${pathname}${qs ? `?${qs}` : ''}`;
}

// BUGFIX-04: the top artist of a search is the server's pick for that query, not a request. Refreshing
// it by name returns that artist's albums only and loses the search's other matches, so a refresh asks
// for the same search and names the pick to keep (an edit can change which owner ranks first).
// Family filters belong to that artist and keep it.
function viewForSearchRefresh(view) {
  const query = String(view?.query || '').trim();
  const searchContext = view?.search_context || {};
  const committedQuery = String(searchContext.committed_query ?? query).trim();
  if (
    !query
    || committedQuery !== query
    || String(searchContext.selected_artist_source || '').trim() !== 'auto_top_match'
    || view.primary_filter_active
    || (view.related_filter_artists || []).length
  ) return view;
  return { ...view, selected_artist: '', search_kept_artist: view.selected_artist };
}

function buildApiUrl(view, options = {}) {
  const resolvedSurface = resolveViewSurface(view);
  const requestedSources = typeof resolveRequestedGallerySources === 'function'
    ? resolveRequestedGallerySources(view, state.gallery?.mainState) : null;
  if (resolvedSurface === 'home') {
    // Home carries a source scope only when it leaves a source out, as /view-data does.
    const homeSources = requestedSources || view.visible_library_categories || [];
    if (homeSources.length === 3 || (!requestedSources && !homeSources.length)) return options.omitSidebar ? '/home-data?omit_sidebar=1' : '/home-data';
    const homeParams = new URLSearchParams(options.omitSidebar ? { omit_sidebar: '1' } : {});
    homeParams.set('gallery_scope', 'all');
    homeSources.forEach(category => homeParams.append('category', category));
    return `/home-data?${homeParams}`;
  }
  const params = new URLSearchParams();
  params.set('surface', resolvedSurface);
  appendPlaylistStateParams(params, view, resolvedSurface);
  if (view.query) params.set('q', view.query);
  if (view.selected_artist) params.set('artist', view.selected_artist);
  else if (view.query && view.search_kept_artist) params.set('keep_artist', view.search_kept_artist);
  if (view.all_artists_active) params.set('all_artists', '1');
  if (resolveViewSeries(view)) params.set('series', resolveViewSeries(view));
  const galleryScope = requestedSources ? 'all' : view.gallery_scope;
  if (galleryScope) params.set('gallery_scope', galleryScope);
  const galleryDisplayMode = normalizeGalleryDisplayMode(view.gallery_display_mode);
  if (galleryDisplayMode !== 'cards') params.set('gallery_display', galleryDisplayMode);
  // The Artist Family panel's saved "All albums" choice: a preference, so the page's address never carries it.
  if (view.selected_artist && !resolveViewSeries(view)
      && typeof getFamilyAllAlbumsPreference === 'function' && getFamilyAllAlbumsPreference()) {
    params.set('family_albums', 'all');
  }
  const selectedArtistFamilyDisplayMode = resolveSelectedArtistFamilyDisplayMode(view);
  if (view.selected_artist && selectedArtistFamilyDisplayMode !== 'grouped') {
    params.set('family_display', selectedArtistFamilyDisplayMode);
  }
  const galleryScalePercent = normalizeGalleryScalePercent(view.gallery_scale_percent);
  if (galleryScalePercent !== 100) params.set('gallery_scale_percent', String(galleryScalePercent));
  (requestedSources || view.visible_library_categories || []).forEach((category) => {
    if (category) params.append('category', category);
  });
  // An Album Top is never tiered, anchored or filtered like artists; its pages follow their own cursor.
  if (resolvedSurface === 'albums' && resolveViewAlbumTop(view)) {
    appendAlbumTopParams(params, view);
    return `/view-data?${params}`;
  }
  // A series is never tiered, anchored or filtered like artists; its pages follow its own order. A return to
  // one of its albums asks for every album up to that one; the series on screen, for all it has loaded.
  if (resolvedSurface === 'albums' && resolveViewSeries(view)) {
    const loadedTo = resolveLoadedSeriesEnd(resolveViewSeries(view));
    if (options.seriesThroughAlbum) params.set('gallery_through_album', String(options.seriesThroughAlbum));
    else if (loadedTo) params.set('gallery_through', loadedTo);
    return `/view-data?${params.toString()}`;
  }
  (view.related_filter_artists || []).forEach((artist) => {
    if (artist) params.append('related_artist', artist);
  });
  if (view.primary_filter_active) params.set('primary_filter', '1');
  appendSearchFilterParams(params, view.search_filters);
  if (resolvedSurface === 'albums' && !view.query && !view.selected_artist
    && !options.payloadTier && !options.rootSidebar
    && !['genre', 'mood', 'style', 'duration_min', 'duration_max', 'related_artist', 'primary_filter']
      .some(key => params.has(key))) {
    params.set('gallery_page_size', '50');
  }
  const galleryAnchorArtist = String(options.galleryAnchorArtist || '').trim();
  if (galleryAnchorArtist) params.set('gallery_anchor_artist', galleryAnchorArtist);
  if (options.omitSidebar) params.set('omit_sidebar', '1');
  if (options.rootSidebar) params.set('root_sidebar', '1');
  if (String(options.payloadTier || '').trim()) {
    params.set('payload_tier', String(options.payloadTier).trim());
  } else if (resolvedSurface === 'albums' && view.selected_artist && !view.query && !options.rootSidebar) {
    params.set('payload_tier', 'gallery_summary');
    // The artist's own loose tracks arrive with its gallery, in the same request.
    params.set('include_non_album', '1');
  } else if (
    options.rootFullPayload
    && resolvedSurface === 'albums'
    && !view.query
    && !view.selected_artist
  ) {
    params.set('payload_tier', 'full');
  }
  if (resolvedSurface === 'albums' && view.selected_artist && !view.query
      && !view.all_artists_active && !options.rootSidebar && options.payloadTier !== 'sidebar') {
    params.set('include_non_album', '1');
  }
  const qs = params.toString();
  return `/view-data${qs ? `?${qs}` : ''}`;
}

function parseUrlStateFromUrl(url, baseOrigin) {
  const u = new URL(url, baseOrigin);
  return {
    surface_request: u.pathname === '/albums' ? 'albums' : u.searchParams.get('surface') || '',
    playlist_id: u.searchParams.get('playlist_id') || '',
    query: u.searchParams.get('q') || '',
    selected_artist: u.searchParams.get('artist') || '',
    ...(u.searchParams.get('album_top') ? {
      selected_album_top: u.searchParams.get('album_top'), album_top_rated: u.searchParams.get('rated') || '',
    } : {}),
    selected_series: u.searchParams.get('series') || '',
    all_artists_active: ['1', 'true', 'yes', 'on'].includes((u.searchParams.get('all_artists') || '').toLowerCase()),
    gallery_scope: u.searchParams.get('gallery_scope') || 'all',
    gallery_display_mode: normalizeGalleryDisplayMode(u.searchParams.get('gallery_display')),
    gallery_scale_percent: normalizeGalleryScalePercent(u.searchParams.get('gallery_scale_percent')),
    visible_library_categories: u.searchParams.getAll('category'),
    related_filter_artists: u.searchParams.getAll('related_artist'),
    primary_filter_active: ['1', 'true', 'yes', 'on'].includes((u.searchParams.get('primary_filter') || '').toLowerCase()),
    search_filters: parseSearchFiltersFromUrlState(u.searchParams),
    ...(u.searchParams.has('family_display')
      ? {
        selected_artist_family_display_mode: normalizeSelectedArtistFamilyDisplayMode(
          u.searchParams.get('family_display'),
        ),
      }
      : {}),
  };
}

function parseUrlState(url) {
  return parseUrlStateFromUrl(url, window.location.origin);
}

// The track-title highlight ranges the server reported, by search and title (owner 2026-11-21: only track names
// are highlighted). The Loose Tracks response carries them; /search/highlights answers for Album Details titles.
// A title the server was asked about and did not match is known, with no ranges. The latest few searches are
// kept: a new search's tracks can arrive while the previous search's page is still shown.
function searchHighlightTexts(query, create = false) {
  state.searchHighlights ||= { byQuery: new Map() };
  const { byQuery } = state.searchHighlights;
  if (!byQuery.has(query) && create) {
    byQuery.set(query, new Map());
    while (byQuery.size > 3) byQuery.delete(byQuery.keys().next().value);
  }
  return byQuery.get(query) || null;
}

function activeSearchHighlightQuery() {
  return String(state?.view?.query || '').trim();
}

function rememberSearchHighlights(highlights, askedTexts = []) {
  const query = String(highlights?.query || '').trim();
  const texts = highlights?.texts;
  if (!query || !texts || typeof texts !== 'object') return;
  const known = searchHighlightTexts(query, true);
  for (const text of askedTexts) known.set(String(text), []);
  for (const [text, ranges] of Object.entries(texts)) {
    if (Array.isArray(ranges)) known.set(text, ranges);
  }
}

function searchHighlightRanges(value) {
  const query = activeSearchHighlightQuery();
  if (!query) return null;
  const ranges = searchHighlightTexts(query)?.get(String(value ?? ''));
  return ranges?.length ? ranges : null;
}

// A search tints a track row when its title or the artist the row shows matches (owner 2026-11-22: "The name
// of the artist should be on the track. And that track should be tinted").
function searchMatchesTrackRow(title, shownArtist) {
  return Boolean(searchHighlightRanges(title) || (shownArtist && searchHighlightRanges(shownArtist)));
}

async function requestSearchHighlights(values) {
  const query = activeSearchHighlightQuery();
  const known = searchHighlightTexts(query);
  const texts = [...new Set((values || []).map((value) => String(value ?? '')).filter(Boolean))]
    .filter((text) => !known?.has(text))
    .slice(0, 1000);
  if (!query || !texts.length) return false;
  const response = await fetch('/search/highlights', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ q: query, texts }),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || !payload?.ok || payload.search_highlights?.query !== query) return false;
  rememberSearchHighlights(payload.search_highlights, texts);
  return true;
}
