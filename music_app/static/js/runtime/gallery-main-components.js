function galleryMainPlural(count, singular) {
  const value = Math.max(0, Number(count || 0));
  return `${value} ${singular}${value === 1 ? '' : 's'}`;
}

function buildGallerySwitchHtml(config = {}) {
  const checked = Boolean(config.checked);
  return `<button class="gallery-switch" id="${escapeHtml(config.id || '')}" type="button" role="switch" aria-checked="${checked ? 'true' : 'false'}"${config.disabled ? ' disabled' : ''}${config.source ? ` data-gallery-source="${escapeHtml(config.source)}"` : ''}>
    <span>${escapeHtml(config.label || '')}</span><span class="gallery-switch__track" aria-hidden="true"><span class="gallery-switch__knob"></span></span>
  </button>`;
}

function buildGalleryInfoGlyphHtml() {
  return ButtonComponent.renderIconSvg('info', { className: 'gallery-info-button__glyph ui-icon--info' });
}

// MusicBrainz stores ISO 3166-1 codes; show the full English country name.
const galleryCountryNames = typeof Intl !== 'undefined' && typeof Intl.DisplayNames === 'function'
  ? new Intl.DisplayNames(['en'], { type: 'region' })
  : null;

function galleryCountryName(country) {
  const value = String(country || '').trim();
  if (!/^[A-Za-z]{2}$/.test(value) || !galleryCountryNames) return value;
  try { return galleryCountryNames.of(value.toUpperCase()) || value; } catch { return value; }
}

// The first item is the highest-voted genre; the server projection is ranked.
// An artist matched under another name shows its MusicBrainz name. Display only: the
// tag changes only through an approved tag edit.
function galleryArtistDisplayName(artist, artistMusicBrainz = null) {
  const credited = String(artistMusicBrainz?.credited_as || '').trim();
  const canonical = String(artistMusicBrainz?.canonical_name || '').trim();
  return credited && canonical ? canonical : String(artist || '');
}

function galleryArtistCountryPillHtml(artistMusicBrainz) {
  const country = galleryCountryName(artistMusicBrainz?.country);
  return country ? `<span class="ui-metadata-pill ui-metadata-pill--country">${escapeHtml(country)}</span>` : '';
}

function galleryArtistGenrePillsHtml(artistMusicBrainz) {
  return (Array.isArray(artistMusicBrainz?.genres) ? artistMusicBrainz.genres : [])
    .map((genre) => String(genre || '').trim())
    .filter(Boolean)
    .map((genre) => (
      genre === 'Genre unavailable'
        ? '<span class="ui-metadata-pill ui-metadata-pill--genre ui-metadata-pill--genre-unavailable">Genre unavailable</span>'
        : `<span class="ui-metadata-pill ui-metadata-pill--genre">${escapeHtml(genre)}</span>`
    ));
}

// Beside the artist's name: everyone's listens, then the country. The gallery bar wraps each pill for its header fit.
function buildGalleryArtistMetadataHtml(artistMusicBrainz = null, artist = '') {
  const pill = galleryArtistCountryPillHtml(artistMusicBrainz);
  return buildGalleryListensHtml('artist', artist) + (pill ? `<span class="gallery-bar__artist-country">${pill}</span>` : '');
}

function buildGalleryArtistGenresHtml(artistMusicBrainz = null) {
  return galleryArtistGenrePillsHtml(artistMusicBrainz)
    .map((pill) => `<span class="gallery-bar__artist-genre">${pill}</span>`).join('');
}

// The Artist info panel shows bare pills: the country, then at most three genres.
function buildGalleryArtistInfoMetadataHtml(artistMusicBrainz = null) {
  return galleryArtistCountryPillHtml(artistMusicBrainz)
    + galleryArtistGenrePillsHtml(artistMusicBrainz).slice(0, 3).join('');
}

// The place of everyone's Last.fm listens of an album (its number) or an artist (its name); ratings-and-love.js
// fills it, now or when the number arrives.
function buildGalleryListensHtml(kind, key) {
  const value = String(key || '').trim();
  if (!value || typeof galleryListensText !== 'function') return '';
  return `<span class="gallery-listens" data-gallery-listens="${kind}" data-listens-key="${escapeHtml(value)}">${galleryListensText(kind, value)}</span>`;
}

function buildGalleryArtistSummaryHtml(albumCount, artistMusicBrainz = null, artist = '') {
  const genreHtml = buildGalleryArtistGenresHtml(artistMusicBrainz);
  return `<span class="gallery-bar__summary-count">${escapeHtml(galleryMainPlural(albumCount, 'album'))}</span><span class="gallery-bar__artist-genres">${genreHtml}</span>`;
}

// The phone header's second line: the count and only the top genre (the country sits on the name's line).
function buildGalleryArtistMobileSummaryHtml(albumCount, artistMusicBrainz = null, artist = '') {
  const [topGenre = ''] = galleryArtistGenrePillsHtml(artistMusicBrainz);
  return `<span class="gallery-bar__summary-count">${escapeHtml(galleryMainPlural(albumCount, 'album'))}</span><span class="gallery-bar__artist-genres">${topGenre ? `<span class="gallery-bar__artist-genre">${topGenre}</span>` : ''}</span>`;
}

const GALLERY_ARTIST_MUSICBRAINZ_REFRESH_MS = 30000;
const GALLERY_ARTIST_MUSICBRAINZ_IDLE_REFRESH_MS = 300000;
// RFC 3229: with its held revision the poll asks for only the artists whose status changed (226).
const GALLERY_ARTIST_MUSICBRAINZ_STATUS_DELTA = 'artist-status-delta';
const galleryArtistMusicBrainzStatus = {
  byArtist: new Map(), rows: new Map(), pending: false, signature: '[]', revision: '', loadedAt: 0, promise: null,
};

function galleryArtistMusicBrainzStatusKey(artist) {
  return String(artist || '').normalize('NFKD').replace(/[̀-ͯ]/g, '')
    .replace(/\s+/g, ' ').trim().toLocaleLowerCase();
}

// Owner-only repair status from the stored review projection; the shared,
// cached Gallery payload never carries it.
function getGalleryArtistMusicBrainzStatus(group = {}) {
  if (group?.artist_musicbrainz_problem || group?.artist_musicbrainz_state) {
    return { problem: group.artist_musicbrainz_problem || null, state: group.artist_musicbrainz_state || '' };
  }
  return galleryArtistMusicBrainzStatus.byArtist.get(galleryArtistMusicBrainzStatusKey(group?.artist)) || { problem: null, state: '' };
}

// Every page of one status answer. The held revision lets the server answer an unchanged status with a
// bodiless 304 (null here), or a changed one with only the changed artists.
async function readGalleryArtistMusicBrainzStatusPages(revision) {
  const artists = [];
  let first = null;
  let cursor = '';
  do {
    const response = await fetch(
      `/api/musicbrainz/artists/status${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
      { headers: { Accept: 'application/json', ...(revision && !cursor ? { 'If-None-Match': revision, 'A-IM': GALLERY_ARTIST_MUSICBRAINZ_STATUS_DELTA } : {}) } },
    );
    if (!response.ok) return null;
    const payload = await response.json();
    if (!Array.isArray(payload?.artists)) return null;
    if (!first) first = { revision: response.headers?.get?.('ETag') || '', changes: response.status === 226 };
    artists.push(...payload.artists);
    cursor = typeof payload.next_cursor === 'string' ? payload.next_cursor : '';
  } while (cursor);
  return { ...first, artists };
}

function refreshGalleryArtistMusicBrainzStatus({ force = false } = {}) {
  if (state.status?.allowed_actions?.['catalogue.enrichment.request'] !== true) {
    galleryArtistMusicBrainzStatus.byArtist.clear();
    galleryArtistMusicBrainzStatus.rows.clear();
    galleryArtistMusicBrainzStatus.pending = false;
    galleryArtistMusicBrainzStatus.signature = '[]';
    galleryArtistMusicBrainzStatus.revision = '';
    return Promise.resolve(false);
  }
  if (galleryArtistMusicBrainzStatus.promise) return galleryArtistMusicBrainzStatus.promise;
  // Poll quickly only while a first lookup is pending; otherwise back off.
  const interval = galleryArtistMusicBrainzStatus.pending
    ? GALLERY_ARTIST_MUSICBRAINZ_REFRESH_MS
    : GALLERY_ARTIST_MUSICBRAINZ_IDLE_REFRESH_MS;
  if (!force && Date.now() - galleryArtistMusicBrainzStatus.loadedAt < interval) {
    return Promise.resolve(false);
  }
  galleryArtistMusicBrainzStatus.promise = readGalleryArtistMusicBrainzStatusPages(galleryArtistMusicBrainzStatus.revision)
    .then((answer) => {
      if (!answer) return false;
      galleryArtistMusicBrainzStatus.revision = answer.revision;
      // A change answer names only the artists whose status changed; any other answer is the whole list.
      const rows = answer.changes ? galleryArtistMusicBrainzStatus.rows : new Map();
      for (const row of answer.artists) {
        const rowKey = row?.local_artist_id ?? `name:${row?.gallery_artist || row?.local_artist_name || ''}`;
        rows.delete(rowKey);
        if ((row?.unresolved_reason && row.problem_occurrence_id != null) || row?.match_state === 'pending') {
          rows.set(rowKey, row);
        }
      }
      galleryArtistMusicBrainzStatus.rows = rows;
      const next = new Map();
      for (const row of rows.values()) {
        // Keyed by the canonical Gallery artist, so alias-combined groups match.
        const key = galleryArtistMusicBrainzStatusKey(row?.gallery_artist || row?.local_artist_name);
        if (!key || next.get(key)?.problem) continue;
        if (row.unresolved_reason && row.problem_occurrence_id != null) {
          next.set(key, { problem: { occurrence_id: String(row.problem_occurrence_id), label: row.unresolved_reason }, state: '' });
        } else if (row.match_state === 'pending') {
          next.set(key, { problem: null, state: 'pending' });
        }
      }
      const signature = JSON.stringify([...next]);
      if (signature === galleryArtistMusicBrainzStatus.signature) return false;
      const previous = galleryArtistMusicBrainzStatus.byArtist;
      const changed = galleryArtistMusicBrainzStatus.loadedAt > 0
        ? new Set([...previous.keys(), ...next.keys()].filter((key) => (
          JSON.stringify(previous.get(key) || null) !== JSON.stringify(next.get(key) || null)
        )))
        : new Set();
      galleryArtistMusicBrainzStatus.signature = signature;
      galleryArtistMusicBrainzStatus.byArtist = next;
      galleryArtistMusicBrainzStatus.pending = [...next.values()].some((value) => value.state === 'pending');
      if (typeof virtualGrid !== 'undefined') virtualGrid?.render?.(true);
      // A finished lookup, re-check or manual match changes the shared Gallery
      // projection (links, pills). Reload the view when it shows such an artist,
      // and only then: a library-wide sync changes many artists every poll.
      const shown = typeof getGalleryMainGroups === 'function' ? getGalleryMainGroups() : [];
      if (changed.size && typeof refreshCurrentViewAfterBackgroundCompletion === 'function'
          && shown.some((group) => changed.has(galleryArtistMusicBrainzStatusKey(group?.artist)))) {
        const openArtistInfo = typeof captureOpenGalleryArtistInfo === 'function'
          ? captureOpenGalleryArtistInfo()
          : null;
        void refreshCurrentViewAfterBackgroundCompletion()
          .then((applied) => {
            if (!applied) return;
            const restoreArtistInfo = () => {
              if (openArtistInfo && typeof restoreOpenGalleryArtistInfo === 'function') {
                restoreOpenGalleryArtistInfo(openArtistInfo);
              } else if (typeof refreshOpenGalleryArtistInfo === 'function') {
                refreshOpenGalleryArtistInfo();
              }
            };
            if (typeof scheduleBrowserAnimationFrame === 'function') {
              scheduleBrowserAnimationFrame(restoreArtistInfo);
            } else {
              restoreArtistInfo();
            }
          })
          .catch(() => {});
      }
      return true;
    })
    .catch(() => false)
    .finally(() => {
      galleryArtistMusicBrainzStatus.loadedAt = Date.now();
      galleryArtistMusicBrainzStatus.promise = null;
    });
  return galleryArtistMusicBrainzStatus.promise;
}

function buildGalleryArtistStatusHtml(config = {}) {
  const problem = config.artistMusicBrainzProblem;
  if (problem?.occurrence_id && problem?.label) {
    return buildSmallAlertHtml({
      severity: 'warning',
      message: problem.label,
      interactive: true,
      attributes: {
        'data-open-musicbrainz-artist-problem': problem.occurrence_id,
        'aria-label': `Open ${problem.label} for ${config.artist || 'artist'}`,
      },
    });
  }
  if (String(config.artistMusicBrainzState || '').trim().toLowerCase() === 'pending') {
    return '<span class="artist-musicbrainz-pending" role="status" aria-label="Metadata pending">Metadata pending<span aria-hidden="true"><span data-pending-dot>.</span><span data-pending-dot>.</span><span data-pending-dot>.</span></span></span>';
  }
  return '';
}

const LIBRARY_SOURCE_MARKERS = Object.freeze({
  hoard: Object.freeze({
    label: 'Hoard',
    drawing: '<path d="M6 23v-7A10 10 0 0 1 16 6h16a10 10 0 0 1 10 10v7M6 23v18h36V23M6 23h15m6 0h15"/><rect x="21" y="19" width="6" height="11" rx="1"/>',
  }),
  new_arrivals: Object.freeze({
    label: 'New Arrivals',
    drawing: '<path d="M8 30V18A10 10 0 0 1 18 8h16a10 10 0 0 1 10 10v12H8ZM18 8a10 10 0 0 1 10 10v12M8 30 3 40h20l5-10M34 30v14M36 18V3h8v8h-8"/>',
  }),
});

function normalizeLibrarySourceCategories(categories = []) {
  const values = Array.isArray(categories) ? categories : [];
  const normalized = new Set(values.map((value) => {
    const category = String(value || '').trim().toLowerCase();
    return category === 'main_library' ? 'main' : category;
  }));
  return ['main', 'hoard', 'new_arrivals'].filter((category) => normalized.has(category));
}

function resolveAlbumSourceMarkerCategories(album = {}) {
  const provenance = Array.isArray(album?.root_provenance?.categories)
    ? album.root_provenance.categories
    : [];
  return normalizeLibrarySourceCategories(provenance.length
    ? provenance
    : [album?.library_root_category || album?.source || 'main_library']);
}

function buildLibrarySourceGlyphHtml(category) {
  const marker = LIBRARY_SOURCE_MARKERS[String(category || '')];
  return marker
    ? `<svg viewBox="0 0 48 48" aria-hidden="true" focusable="false">${marker.drawing}</svg>`
    : '';
}

function buildAlbumSourceMarkerItemsHtml(categories = []) {
  // INT-040: on mobile the sources are colorful icon badges on the album art, never printed names.
  const presentation = typeof usesMobilePageLayout === 'function' && usesMobilePageLayout() ? 'badge' : '';
  return normalizeLibrarySourceCategories(categories)
    .filter((category) => LIBRARY_SOURCE_MARKERS[category])
    .map((category) => {
      const marker = LIBRARY_SOURCE_MARKERS[category];
      return buildSmallAlertHtml({
        severity: 'info',
        tone: category,
        message: marker.label,
        iconHtml: buildLibrarySourceGlyphHtml(category),
        className: `album-details-source-marker album-details-source-marker--${category}`,
        focusable: true,
        presentation,
      });
    })
    .join('');
}

function buildAlbumCoverSourceMarkersHtml(album = {}) {
  const items = buildAlbumSourceMarkerItemsHtml(resolveAlbumSourceMarkerCategories(album));
  return items
    ? `<div class="album-details-source-markers album-details-cover-source-markers">${items}</div>`
    : '';
}

function buildFilterPillHtml(config = {}) {
  const label = String(config.label || '');
  const selected = Boolean(config.selected);
  const partClass = (part) => {
    const extra = String(config.partClasses?.[part] || '').trim();
    return `ui-filter-pill__${part}${extra ? ` ${escapeHtml(extra)}` : ''}`;
  };
  const dataAttributes = Object.entries(config.dataAttributes || {})
    .filter(([name]) => /^[a-z][a-z0-9-]*$/u.test(name))
    .map(([name, value]) => ` data-${name}="${escapeHtml(value)}"`)
    .join('');
  const artwork = String(config.artworkHtml || '');
  const count = config.count === undefined || config.count === null
    ? '' : `<span class="${partClass('count')}">${escapeHtml(config.count)}</span>`;
  return `<button class="ui-filter-pill${config.className ? ` ${escapeHtml(config.className)}` : ''}${selected ? ' is-active' : ''}${config.modifierClassName ? ` ${escapeHtml(config.modifierClassName)}` : ''}" type="button" title="${escapeHtml(config.title || label)}" aria-label="${escapeHtml(config.ariaLabel || label)}" aria-pressed="${selected ? 'true' : 'false'}"${dataAttributes}${config.draggable === false ? ' draggable="false"' : ''}><span class="${partClass('marker')}" aria-hidden="true"></span>${artwork ? `<span class="${partClass('artwork')}" aria-hidden="true">${artwork}</span>` : ''}<span class="${partClass('label')}">${escapeHtml(label)}</span>${count}</button>`;
}

function buildGalleryBarContentsHtml(config = {}) {
  const pageHeading = config.pageHeading === true;
  const titleHtml = Object.hasOwn(config, 'titleHtml')
    ? String(config.titleHtml || '')
    : escapeHtml(config.title || '');
  const summaryHtml = Object.hasOwn(config, 'summaryHtml')
    ? String(config.summaryHtml || '')
    : escapeHtml(config.summary || '');
  const titleId = config.titleId ? ` id="${escapeHtml(config.titleId)}"` : '';
  const summaryId = config.summaryId ? ` id="${escapeHtml(config.summaryId)}"` : '';
  const summaryLive = config.summaryLive ? ` aria-live="${escapeHtml(config.summaryLive)}"` : '';
  const title = pageHeading
    ? `<h1 class="gallery-bar__title"${titleId}>${titleHtml}</h1>`
    : `<div class="gallery-bar__title"${titleId}>${titleHtml}</div>`;
  const summary = config.showSummary === false
    ? ''
    : `${pageHeading ? '<p' : '<span'} class="gallery-bar__summary"${summaryId}${summaryLive}${config.dynamicContext ? ' data-gallery-context-summary' : ''}>${summaryHtml}${pageHeading ? '</p>' : '</span>'}`;
  const mobileSummary = config.dynamicContext
    ? `<span class="gallery-bar__artist-mobile-summary" data-gallery-context-mobile-summary${config.mobileSummaryHidden ? ' hidden' : ''}>${String(config.mobileSummaryHtml || '')}</span>`
    : '';
  const actionClasses = ['gallery-bar__actions', String(config.actionsClassName || '').trim()].filter(Boolean).join(' ');
  const actionId = config.actionsId ? ` id="${escapeHtml(config.actionsId)}"` : '';
  const actionHidden = config.actionsHidden ? ' hidden' : '';
  return `${String(config.leadingHtml || '')}<div class="gallery-bar__context">${title}${mobileSummary}${summary}</div><div class="${actionClasses}"${actionId}${actionHidden}>${String(config.actionsHtml || '')}</div>`;
}

function buildGalleryBarHtml(config = {}) {
  const isSingleArtist = config.contextKind === 'single-artist';
  const isArtist = config.contextKind === 'artist' || isSingleArtist;
  const isFamily = config.contextKind === 'family';
  const title = isArtist
    ? galleryArtistDisplayName(config.artist, config.artist_musicbrainz)
    : (isFamily ? `${config.primaryArtist} family` : 'Gallery');
  const summary = isArtist
    ? galleryMainPlural(config.albumCount, 'album')
    : `${galleryMainPlural(config.artistCount, 'artist')} · ${galleryMainPlural(config.albumCount, 'album')}`;
  const info = isArtist ? `<button class="gallery-info-button" type="button" data-artist-info-trigger="1" data-artist="${escapeHtml(config.artist || '')}" aria-label="Information about ${escapeHtml(config.artist || '')}" aria-expanded="false">${buildGalleryInfoGlyphHtml()}</button>` : '';
  const pills = isArtist ? buildGalleryArtistMetadataHtml(config.artist_musicbrainz, config.artist) : '';
  const summaryHtml = isArtist ? buildGalleryArtistSummaryHtml(config.albumCount, config.artist_musicbrainz, config.artist) : escapeHtml(summary);
  const mobileSummaryHtml = isArtist
    ? buildGalleryArtistMobileSummaryHtml(config.albumCount, config.artist_musicbrainz, config.artist)
    : '';
  const actionsHtml = `
      <button class="gallery-action-button" type="button" data-gallery-bar-action="artist-family" aria-label="Artist Family" aria-controls="artist-family-panel" aria-expanded="false"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="8" cy="8" r="3"/><circle cx="17" cy="9" r="2.5"/><path d="M3 19c.5-3.5 2.2-5.2 5-5.2s4.5 1.7 5 5.2M14 14.5c3.5-.8 5.8.8 6.5 4.5"/></svg></button>
      <div class="gallery-view-cluster unfolding-action-button" id="gallery-view-cluster-options" data-gallery-view-cluster><button class="gallery-view-choice action-button unfolding-action-button__action" type="button" tabindex="-1" data-gallery-view-choice="list" aria-label="Rows" title="Rows"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M9 3v7M9 14v7"/></svg></button><button class="gallery-view-choice action-button unfolding-action-button__action" type="button" tabindex="-1" data-gallery-view-choice="covers" aria-label="No info" title="No info"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="m5 17 5-5 3 3 2-2 4 4"/></svg></button><button class="gallery-view-choice action-button unfolding-action-button__action is-active" type="button" data-gallery-bar-action="view" data-gallery-view-choice="cards" aria-label="Cards" title="Cards" aria-controls="gallery-view-cluster-options" aria-expanded="false"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 15h18M7 18h6"/></svg></button></div>
      <button class="gallery-action-button" type="button" data-gallery-bar-action="album-types" aria-label="Album types" aria-controls="gallery-album-types-menu" aria-expanded="false"><svg viewBox="0 0 24 24" aria-hidden="true" stroke-linecap="round" stroke-linejoin="round"><path d="M5 17H4a2 2 0 0 1-2-2V6a2 2 0 0 1 1.5-1.94l8-2A2 2 0 0 1 14 4v1"/><path d="M8 20H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v1"/><rect x="8" y="8" width="14" height="14" rx="2"/><path fill="currentColor" fill-rule="evenodd" stroke="none" d="M19 15a4 4 0 1 1-8 0 4 4 0 0 1 8 0Zm-3 0a1 1 0 1 0-2 0 1 1 0 0 0 2 0Z"/></svg></button>`;
  return buildGalleryBarContentsHtml({
    titleHtml: `<span data-gallery-context-name>${escapeHtml(title)}</span>${info}<span class="gallery-bar__artist-metadata" data-gallery-context-metadata${isArtist ? '' : ' hidden'}>${pills}</span><span class="gallery-bar__artist-divider gallery-divider__line" data-gallery-context-artist-divider hidden></span><span class="gallery-bar__artist-total" data-gallery-context-inline-total hidden></span>`,
    summaryHtml,
    mobileSummaryHtml,
    mobileSummaryHidden: !isArtist,
    dynamicContext: true,
    actionsHtml,
  });
}

function buildArtistFamilyPanelHtml(config = {}) {
  const combineSwitch = buildGallerySwitchHtml({
    id: 'artist-family-combine-similar',
    label: 'Combine similar artists',
    checked: Boolean(config.combineSimilarArtists),
  }).replace('<button ', '<button data-toggle-combine-similar-artists="1" ');
  return `<aside class="artist-family-panel" data-artist-family-panel aria-label="${escapeHtml(config.title || 'Artist Family')}" aria-hidden="true" hidden><header><div class="artist-family-panel__heading"><div class="artist-family-panel__title-row"><h2 data-gallery-family-panel-title title="${escapeHtml(config.title || 'Artist Family')}">${escapeHtml(config.title || 'Artist Family')}</h2><span aria-hidden="true">•</span><span data-gallery-family-panel-total>${escapeHtml(config.albumTotal || '')}</span></div><p>Select or unselect an artist to update Gallery.</p></div></header><div class="artist-family-panel__combine-row">${combineSwitch}</div><div class="artist-family-panel__body gallery-scrollbar">${String(config.bodyHtml || '')}</div></aside>`;
}

function buildGalleryEmptySelectionHtml(message = 'Select at least one artist in Artist Family.') {
  return `<div class="gallery-empty-selection" data-gallery-empty-selection role="status">${escapeHtml(message)}</div>`;
}

// An artist shown with no albums in the selected sources (owner, 2026-12-01): Show all sources
// turns every source back on.
function buildGallerySourceFilterEmptyHtml() {
  const showAll = ButtonComponent.renderButton({ label: 'Show all sources', attributes: { 'data-gallery-show-all-sources': '1' } });
  return `<div class="gallery-empty-selection" data-gallery-source-filter-empty><p role="status">No albums in the selected sources</p>${showAll}</div>`;
}

// A view the server could not be reached for: the centered OfflineNotice message in place of its
// albums, [detail] under the "Offline" or "Server unavailable" title.
function buildGalleryUnreachableHtml(detail) {
  return `<div class="gallery-unreachable" data-gallery-unreachable>${buildOfflineNoticeHtml({ variant: 'message', title: serverUnreachableTitle(), message: detail })}</div>`;
}

function buildGalleryDividerHtml(config = {}) {
  return `<div class="gallery-divider"><span>${escapeHtml(config.label || 'Family')}</span><span class="gallery-divider__line"></span><span>${escapeHtml(galleryMainPlural(config.albumCount, 'album'))}</span></div>`;
}

function buildFamilyArtistHeaderHtml(config = {}) {
  const status = buildGalleryArtistStatusHtml(config);
  const info = `<button class="gallery-info-button" type="button" data-artist-info-trigger="1" data-artist="${escapeHtml(config.infoArtist || config.artist || '')}" aria-label="Information about ${escapeHtml(config.infoArtist || config.artist || '')}" aria-expanded="false">${buildGalleryInfoGlyphHtml()}</button>`;
  return `<div class="family-artist-header" data-scroll-artist="${escapeHtml(config.artist || '')}" data-gallery-album-count="${Math.max(0, Number(config.albumCount || 0))}"><h2 class="artist-name">${escapeHtml(config.artist || '')}</h2>${info}<span class="artist-musicbrainz-status">${status}</span><span class="gallery-divider__line"></span>${buildGalleryListensHtml('artist', config.infoArtist || config.artist)}<span>${escapeHtml(galleryMainPlural(config.albumCount, 'album'))}</span></div>`;
}

function buildGalleryRatingHtml(config = {}) {
  const maximum = Math.max(1, Number(config.maximum || 10));
  const value = Math.max(0, Math.min(maximum, Number(config.value || 0)));
  const dataAttributes = Object.entries(config.dataAttributes || {})
    .filter(([name]) => /^[a-z0-9-]+$/.test(name))
    .map(([name, attributeValue]) => ` data-${name}="${escapeHtml(attributeValue)}"`)
    .join('');
  const points = Array.from({ length: maximum }, (_unused, index) => {
    const rating = index + 1;
    const filled = index < value;
    const choice = config.interactive ? ` data-rating-choice="${rating}"` : '';
    return filled
      ? `<span class="star filled"${choice}>&#9733;</span>`
      : `<span class="star"${choice}>&#9734;</span>`;
  }).join('');
  const className = ['rating-row', config.interactive ? 'is-interactive' : '', config.className].filter(Boolean).join(' ');
  const label = escapeHtml(config.label || `Rated ${value} out of ${maximum}`);
  const text = value || config.interactive ? `<div class="rating-text">${value ? `${value}/${maximum}` : ''}</div>` : '';
  const opening = `<div class="${escapeHtml(className)}" data-rating-value="${value}" data-rating-maximum="${maximum}"${dataAttributes}>`;
  if (!config.interactive) return `${opening}<div class="stars" role="img" aria-label="${label}">${points}</div>${text}</div>`;
  // One keyboard stop for the whole rating. The button takes the stars' place where they are too small to hit.
  const valueText = value ? `${value} out of ${maximum}` : 'Not rated';
  return `${opening}<div class="stars" role="slider" tabindex="0" aria-label="${label}" aria-valuemin="0" aria-valuemax="${maximum}" aria-valuenow="${value}" aria-valuetext="${valueText}">${points}</div>${text}<button class="rating-sheet-open" type="button" data-open-rating-sheet="1" data-rating-short="${value ? `${value}/${maximum}` : '&#9734;'}" aria-label="Change rating. ${valueText}"></button></div>`;
}

function buildGalleryCardInfoHtml(config = {}) {
  const count = Math.max(0, Number(config.trackCount || 0));
  const artist = String(config.artist ?? '').trim();
  const year = String(config.year ?? '').trim();
  const metadata = `${artist ? `<span class="gallery-card__artist"><span data-gallery-metadata-text>${escapeHtml(artist)}</span></span>` : ''}${year ? `<span class="gallery-card__year">${artist ? '· ' : ''}${escapeHtml(year)}</span>` : ''}`;
  const statusHtml = `${String(config.sourceActionsHtml || '')}${String(config.ratingHtml || '')}`;
  const title = config.openAttributes
    ? `<button class="album-open-trigger album-title-button" type="button" tabindex="-1" aria-label="${escapeHtml(config.title || '')}" ${config.openAttributes}><span data-gallery-metadata-text>${escapeHtml(config.title || '')}</span></button>`
    : escapeHtml(config.title || '');
  return `<div class="album-body gallery-card-info"><h3 class="album-title">${title}</h3><div class="album-meta-row"><div class="album-subtitle gallery-card__metadata">${metadata}</div></div>${statusHtml ? `<div class="gallery-card__status-group">${statusHtml}</div>` : ''}<div class="chip-row"><span class="track-count-group"><span class="track-count">${count} track${count === 1 ? '' : 's'}</span>${buildGalleryListensHtml('album', config.albumId)}</span><span class="album-length">${escapeHtml(config.lengthDisplay || '')}</span></div></div>`;
}
