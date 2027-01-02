function getAlbumCardVersionKey(album) {
  if (typeof getTrackModalAlbumVersionKey === 'function') {
    return getTrackModalAlbumVersionKey(album);
  }
  if (!album) return '';
  const normalize = (value) => String(value ?? '').trim().toLocaleLowerCase();
  return JSON.stringify([
    normalize(getAlbumRequestKey(album) || getAlbumIdentity(album)),
    normalize(album.album_artist || album.artist),
    normalize(album.name || album.album),
    normalize(album.year),
    normalize(album.edition),
  ]);
}

function albumCardHtml(album, options = {}) {
  // An applied MusicBrainz data correction (display_title, S4) shows in place of the tag.
  const displayName = album?.display_title || album?.display_name || album?.name || '';
  const displayYear = albumShownYear(album);
  const albumMissing = String(album?.inventory_status || '').trim().toLowerCase() === 'missing';
  const summary = getAlbumCardSummary(album);
  const ratingMarkup = buildAlbumRatingHtml(album);
  const albumKey = getAlbumRequestKey(album);
  const albumVersionKey = getAlbumCardVersionKey(album);
  const albumFallback = JSON.stringify({
    album_id: album?.album_id || album?.id || null,
    key: getAlbumRequestKey(album),
    name: String(album?.name || ''),
    album_artist: String(album?.album_artist || ''),
    year: album?.year ?? '',
    edition: String(album?.edition || ''),
    identity_revision: album?.identity_revision !== null
      && album?.identity_revision !== undefined
      && Number.isSafeInteger(Number(album.identity_revision))
      ? Number(album.identity_revision)
      : null,
    preview_only: Boolean(album?.preview_only),
    track_count_preview: Number(album?.track_count_preview || 0),
    copy_track_count: Number(album?.copy_track_count || 0),
    total_duration_seconds: Number(album?.total_duration_seconds || 0),
    total_duration_display: String(album?.total_duration_display || ''),
    cover_ref: String(album?.cover_ref || ''),
    cover_preview_url: String(album?.cover_preview_url || ''),
    cover_revision: String(album?.cover_revision || ''),
    cover_file_sha256: String(album?.cover_file_sha256 || ''),
    remote_cover_url: String(album?.remote_cover_url || ''),
    remote_cover_thumbnail_url: String(album?.remote_cover_thumbnail_url || ''),
    inventory_status: String(album?.inventory_status || ''),
    missing_since: String(album?.missing_since || ''),
    root_provenance: { categories: getAlbumCardSourceCategories(album).map((category) => category === 'main' ? 'main_library' : category) },
    library_root_category: album?.library_root_category,
    has_duplicate_files: album?.has_duplicate_files === true,
    allowed_actions: album?.allowed_actions && typeof album.allowed_actions === 'object'
      ? album.allowed_actions
      : {},
  });
  const localCoverRef = escapeHtml(String(album?.cover_ref || '').trim());
  const remoteCoverUrl = escapeHtml(String(album?.remote_cover_thumbnail_url || album?.remote_cover_url || '').trim());
  const coverHtml = albumMissing
    ? ''
    : (albumHasDisplayCover(album)
      ? buildAlbumCardCoverHtml(album, {
        coverPriority: options.coverPriority,
        localCoverRef,
        remoteCoverUrl,
      })
      : '<div class="cover-placeholder">No cover art</div>');
  const actionHtml = albumMissing
    ? buildSmallAlertHtml({ severity: 'error', message: 'Files missing' })
    : '';
  const artboxHtml = buildAlbumArtboxHtml({
    state: albumMissing ? 'missing' : (albumHasDisplayCover(album) ? 'ready' : 'empty'),
    label: albumMissing
      ? `${displayName} artwork unavailable. Files missing.`
      : `Album cover for ${displayName}`,
    coverHtml,
    actionHtml,
  });
  return buildGalleryCardHtml({
    identity: getAlbumCardNodeIdentity(album),
    renderKey: getAlbumCardRenderKey(album),
    albumKey,
    albumVersionKey,
    albumFallback,
    openLabel: `Open ${displayName} tracklist${albumMissing ? '. Files missing' : ''}`,
    title: displayName,
    position: albumTopPosition(album),
    positionOnCover: Boolean(state?.view?.album_top?.positions_on_cover),
    positionShaded: state?.view?.album_top?.shade_positions !== false,
    edition: albumTitleEdition(album, album?.card_edition || ''),
    titleLatin: galleryLatinFormShown(album?.title_latin_language) ? album?.title_latin : '',
    titleLatinLanguage: album?.title_latin_language,
    artist: album.display_artist || album.album_artist,
    artistCredit: album.artist_credit_links,
    year: displayYear,
    genres: album?.musicbrainz_genres,
    artistRomanized: galleryRomanizedArtistName(album.display_artist || album.album_artist),
    ratingHtml: ratingMarkup,
    trackCount: summary.trackCount,
    lengthDisplay: summary.lengthDisplay,
    artboxHtml,
    sourceCategories: getAlbumCardSourceCategories(album),
    hasDuplicateFiles: album?.has_duplicate_files === true,
    displayMode: options.displayMode || state?.gallery?.mainState?.view || state?.view?.gallery_display_mode,
  });
}

// Its place in the Album Top on screen, when that top shows the numbers.
function albumTopPosition(album) {
  return typeof state !== 'undefined' && state?.view?.album_top?.show_positions ? Number(album?.album_top_number) || 0 : 0;
}

function getAlbumCardSourceCategories(album) {
  const categories = typeof resolveGalleryAlbumSources === 'function'
    ? resolveGalleryAlbumSources(album)
    : (Array.isArray(album?.root_provenance?.categories)
      ? album.root_provenance.categories
      : [album?.library_root_category || 'main_library']);
  const normalized = categories.map((category) => category === 'main_library' ? 'main' : category);
  return ['main', 'hoard', 'new_arrivals'].filter((category) => normalized.includes(category));
}

function refreshRetainedAlbumCardActions(retainedCard, nextCard) {
  // The fresh render knows whether a surface acting on this album is open (setAlbumCardSurface).
  retainedCard.toggleAttribute?.('data-album-surface-open', nextCard.hasAttribute?.('data-album-surface-open') === true);
  const freshAction = nextCard.querySelector?.('[data-open-tracklist="1"]');
  if (!freshAction) return;
  retainedCard.querySelectorAll?.('[data-open-tracklist="1"]').forEach((action) => {
    ['data-album', 'data-album-key', 'data-album-version-key'].forEach((name) => {
      const value = freshAction.getAttribute(name);
      if (value === null) action.removeAttribute(name);
      else action.setAttribute(name, value);
    });
  });
}

function getAlbumCardRenderKey(album) {
  const summary = getAlbumCardSummary(album);
  return JSON.stringify([
    getAlbumCardNodeIdentity(album),
    getAlbumCardVersionKey(album),
    albumTopPosition(album),
    Boolean(state?.view?.album_top?.positions_on_cover),
    state?.view?.album_top?.shade_positions !== false,
    String(album?.name || ''),
    String(album?.display_name || ''),
    String(album?.album_artist || ''),
    String(album?.year || ''),
    String(album?.display_year || ''),
    String(album?.display_edition_year || ''),
    Array.isArray(album?.musicbrainz_genres) ? album.musicbrainz_genres : [],
    String(album?.card_edition || ''),
    String(album?.title_latin || ''),
    galleryRomanizedArtistName(album?.display_artist || album?.album_artist),
    getAlbumCardRating(album),
    Number(summary.trackCount || 0),
    String(summary.lengthDisplay || ''),
    albumHasDisplayCover(album) ? buildAlbumDisplayCoverUrl(album) : '',
    String(album?.cover_ref || '').trim(),
    String(album?.remote_cover_thumbnail_url || album?.remote_cover_url || '').trim(),
    String(album?.inventory_status || ''),
    String(album?.missing_since || ''),
    getAlbumCardSourceCategories(album),
    album?.has_duplicate_files === true,
    String(state?.gallery?.mainState?.view || state?.view?.gallery_display_mode || 'cards'),
  ]);
}

function getAlbumCardNodeIdentity(album) {
  return getAlbumRequestKey(album) || getAlbumIdentity(album);
}

function getAlbumCardSummary(album) {
  // An album with copies counts the copy the server counted (DUP-COUNT-01), never its copies' tracks summed.
  const copyTrackCount = Number(album?.copy_track_count || 0);
  if (copyTrackCount > 0) {
    return {
      trackCount: copyTrackCount,
      lengthDisplay: album.copy_total_duration_display
        || formatAlbumDuration(Number(album.copy_total_duration_seconds || 0)),
    };
  }
  const tracks = Array.isArray(album?.tracks) ? album.tracks : [];
  const previewTrackCount = Number(album?.track_count_preview || 0);
  const totalTrackCount = album?.preview_only === true
    ? Math.max(tracks.length, previewTrackCount)
    : (tracks.length || previewTrackCount);
  const totalSeconds = Number(album?.total_duration_seconds || 0);
  const totalLengthDisplay = album?.total_duration_display || formatAlbumDuration(totalSeconds);
  if (album?.preview_only === true || !tracks.length || typeof groupAlbumTracks !== 'function') {
    return {
      trackCount: totalTrackCount,
      lengthDisplay: totalLengthDisplay,
    };
  }
  const grouped = groupAlbumTracks(tracks);
  const groups = Array.isArray(grouped?.groups) ? grouped.groups : [];
  const mainGroups = groups.filter((group) => !group?.isBonus);
  const bonusGroups = groups.filter((group) => Boolean(group?.isBonus));
  if (!bonusGroups.length || !mainGroups.length) {
    return {
      trackCount: totalTrackCount,
      lengthDisplay: totalLengthDisplay,
    };
  }
  const trackCount = mainGroups.reduce((sum, group) => sum + ((Array.isArray(group?.tracks) ? group.tracks.length : 0)), 0);
  const seconds = mainGroups.reduce(
    (sum, group) => sum + (Array.isArray(group?.tracks)
      ? group.tracks.reduce((inner, track) => inner + (Number(track?.duration_seconds || 0) || 0), 0)
      : 0),
    0,
  );
  return {
    trackCount: trackCount || totalTrackCount,
    lengthDisplay: formatAlbumDuration(seconds) || totalLengthDisplay,
  };
}

function buildAlbumCardCoverHtml(album, options = {}) {
  if (!albumHasDisplayCover(album)) {
    return '<div class="cover-placeholder">No cover art</div>';
  }
  const coverPriority = ['visible', 'background'].includes(options.coverPriority)
    ? options.coverPriority
    : 'near';
  const loadingAttribute = coverPriority === 'visible' ? 'eager' : 'lazy';
  const fetchPriorityAttribute = coverPriority === 'visible' ? 'high' : 'low';
  const coverSrc = buildAlbumDisplayCoverUrl(album);
  const localCoverRef = typeof options.localCoverRef === 'string'
    ? options.localCoverRef
    : escapeHtml(String(album?.cover_ref || '').trim());
  const remoteCoverUrl = typeof options.remoteCoverUrl === 'string'
    ? options.remoteCoverUrl
    : escapeHtml(String(album?.remote_cover_thumbnail_url || album?.remote_cover_url || '').trim());
  const coverAlt = escapeHtml(`Album cover for ${album.display_name || album.name}`);
  // elementtiming: the browser records when it paints each cover (the gallery-artwork performance target reads it).
  return `<img loading="${loadingAttribute}" fetchpriority="${fetchPriorityAttribute}" decoding="async" elementtiming="gallery-cover" data-gallery-cover-priority="${coverPriority}" data-gallery-cover-src="${coverSrc}" data-production-cover-src="${coverSrc}" data-cover-visual-state="pending" aria-hidden="true" alt="${coverAlt}" data-cover-ref="${localCoverRef}" data-remote-cover-url="${remoteCoverUrl}" onload="handleAlbumDisplayCoverImageLoad(this)" onerror="handleAlbumDisplayCoverImageError(this)">`;
}

// Attributes a decoded replacement must not take over: its own address, and the loader's pending markers.
const DECODED_CARD_COVER_SKIPPED_ATTRIBUTES = new Set([
  'src', 'srcset', 'data-pending-cover-src', 'data-gallery-cover-src', 'data-gallery-cover-loading',
]);

// The card's picture turns to `coverSrc` only once that picture has decoded: the decoded image itself takes the shown
// image's place, so the old pixels stay until then and the new picture is fetched once (saved-cover addresses are
// not cached). A newer change to the same card wins. A picture that fails to decode goes through the card's loader.
function swapDecodedAlbumCardCover(image, coverSrc, coverRef, redraw) {
  image.setAttribute('data-pending-cover-src', coverSrc);
  const next = new Image();
  next.decoding = 'async';
  next.src = coverSrc;
  Promise.resolve(next.decode()).then(() => {
    if (image.getAttribute('data-pending-cover-src') !== coverSrc || !image.isConnected) return;
    Array.from(image.attributes || []).forEach(({ name, value }) => {
      if (!DECODED_CARD_COVER_SKIPPED_ATTRIBUTES.has(name)) next.setAttribute(name, value);
    });
    next.setAttribute('data-production-cover-src', coverSrc);
    next.setAttribute('data-cover-ref', coverRef);
    next.setAttribute('data-cover-visual-state', 'ready');
    image.replaceWith(next);
  }, () => {
    if (image.getAttribute('data-pending-cover-src') === coverSrc && image.isConnected) redraw();
  });
}

// A redrawn card (new title, count, cover or any other render-key change) keeps the decoded picture it shows: the
// same picture stays as it is, and a new one takes its place only once decoded. Without this the fresh image is empty
// and fades in from the loader (owner 2026-12-11: "I still saw art blinking in the gallery after a change of cover").
function carryDecodedAlbumCardCover(existingCard, nextCard, activate) {
  const shown = existingCard?.querySelector?.('.cover img[data-production-cover-src]');
  const fresh = nextCard?.querySelector?.('.cover img[data-production-cover-src]');
  if (!(shown instanceof HTMLImageElement) || !(fresh instanceof HTMLImageElement)) return;
  if (!shown.complete || !(Number(shown.naturalWidth || 0) > 0)) return;
  const coverSrc = String(fresh.getAttribute('data-production-cover-src') || '').trim();
  if (!coverSrc || typeof fresh.replaceWith !== 'function') return;
  fresh.replaceWith(shown);
  if (String(shown.getAttribute('data-production-cover-src') || '').trim() === coverSrc) {
    shown.removeAttribute('data-pending-cover-src');
    return;
  }
  if (typeof Image !== 'function') {
    shown.replaceWith(fresh);
    return;
  }
  swapDecodedAlbumCardCover(shown, coverSrc, String(fresh.getAttribute('data-cover-ref') || ''), () => {
    shown.replaceWith(fresh);
    activate(fresh.parentElement);
  });
}

// A card whose decoded picture already is the album's cover keeps it: the same address, or (`savedPictureShown`)
// the picture a cover save chose and showed at once, now confirmed under its saved address. A decoded card turns to
// a new cover only once it has decoded. The card's render key names the saved cover, so a later gallery render
// reuses the card instead of drawing it again (owner 2026-12-11: "it got selected in the gallery in the background
// - and then it reloaded extra time"; "There should be no blinking ... not even for a split second").
function refreshRenderedAlbumCoverOnly(updatedAlbum, options = {}) {
  if (!updatedAlbum) return;
  const updatedSignature = getAlbumIdentity(updatedAlbum);
  const updatedRequestKey = getAlbumRequestKey(updatedAlbum);
  if (!updatedSignature && !updatedRequestKey) return;
  const coverSrc = albumHasDisplayCover(updatedAlbum) ? buildAlbumDisplayCoverUrl(updatedAlbum) : '';
  const renderKey = getAlbumCardRenderKey(updatedAlbum);
  document.querySelectorAll('.album-card').forEach((card) => {
    const trigger = card.querySelector('[data-open-tracklist="1"][data-album-key]');
    if (!(trigger instanceof HTMLElement)) return;
    const triggerAlbumKey = String(trigger.getAttribute('data-album-key') || '').trim();
    if (triggerAlbumKey !== updatedRequestKey && triggerAlbumKey !== updatedSignature) return;
    if (updatedSignature) {
      state.gallery.albumIndex.set(updatedSignature, updatedAlbum);
    }
    if (updatedRequestKey) {
      state.gallery.albumIndex.set(updatedRequestKey, updatedAlbum);
    }
    card.querySelectorAll('[data-album-key]').forEach((element) => {
      element.setAttribute('data-album-key', updatedRequestKey || updatedSignature);
    });
    card.setAttribute('data-gallery-card-render-key', renderKey);
    const coverButton = card.querySelector('.cover.album-open-trigger');
    if (coverButton) {
      const previousImage = coverButton.querySelector('img[data-production-cover-src]');
      const previousProductionUrl = String(previousImage?.getAttribute('data-production-cover-src') || '').trim();
      const previousDecoded = previousImage instanceof HTMLImageElement
        && previousImage.complete && Number(previousImage.naturalWidth || 0) > 0;
      const coverRef = String(updatedAlbum.cover_ref || '').trim();
      const redraw = () => {
        if (
          previousProductionUrl
          && typeof galleryCoverPreviewCache !== 'undefined'
          && typeof galleryCoverPreviewCache.invalidate === 'function'
        ) {
          galleryCoverPreviewCache.invalidate(previousProductionUrl);
        }
        coverButton.innerHTML = buildAlbumCardCoverHtml(updatedAlbum);
        if (
          typeof virtualGrid !== 'undefined'
          && typeof virtualGrid.activateGalleryCoverImages === 'function'
        ) {
          virtualGrid.activateGalleryCoverImages(coverButton);
        }
      };
      const savedPictureShown = options.savedPictureShown === true && !previousImage.hasAttribute('data-pending-cover-src');
      if (coverSrc && previousDecoded && (previousProductionUrl === coverSrc || savedPictureShown)) {
        previousImage.removeAttribute('data-pending-cover-src');
        previousImage.setAttribute('data-production-cover-src', coverSrc);
        previousImage.setAttribute('data-cover-ref', coverRef);
        return;
      }
      if (coverSrc && previousDecoded && typeof Image === 'function') {
        swapDecodedAlbumCardCover(previousImage, coverSrc, coverRef, redraw);
        return;
      }
      redraw();
    }
  });
}

function getAlbumRequestKey(album) {
  return String(album?.album_ref || album?.key || '').trim() || getAlbumPathSignature(album);
}

// What history and addresses may keep of an album: its reference or key, else its id, never its file paths
// (the path signature names an album only in memory). Empty when it has none of those.
function getAlbumHistoryKey(album) {
  const named = String(album?.album_ref || album?.key || '').trim();
  if (named) return named;
  const id = Number(album?.album_id);
  return Number.isInteger(id) && id > 0 ? `id:${id}` : '';
}

// A path signature kept by an earlier build: one or more track paths.
function isPathLikeAlbumKey(value) {
  return /\.(?:mp3|flac|m4a|mp4|ogg|oga|opus|wav|aac|wma|ape|aiff?|alac|dsf|wv|tta)(?:\||$)/i.test(String(value || ''));
}

function getAlbumIdentity(album) {
  return getAlbumPathSignature(album) || getAlbumRequestKey(album);
}

function indexGalleryAlbums(groupsList, albumIndex) {
  (Array.isArray(groupsList) ? groupsList : []).forEach((group) => {
    (Array.isArray(group?.albums) ? group.albums : []).forEach((album) => {
      const key = getAlbumIdentity(album);
      const requestKey = getAlbumRequestKey(album);
      const versionKey = getAlbumCardVersionKey(album);
      const historyKey = getAlbumHistoryKey(album);
      if (key) albumIndex.set(key, album);
      if (requestKey) albumIndex.set(requestKey, album);
      if (versionKey) albumIndex.set(versionKey, album);
      if (historyKey) albumIndex.set(historyKey, album);
    });
  });
  return albumIndex;
}

function artistSectionGroupKey(group) {
  return String(group?.display_artist_key || group?.artist || '');
}

function rebuildAlbumIndex(groupsList) {
  state.gallery.albumIndex = indexGalleryAlbums(groupsList, new Map());
}

function getIndexedAlbum(albumKey) {
  return state.gallery.albumIndex.get(String(albumKey || '').trim()) || null;
}

// A card gesture acts on the album its card shows. Invalidating a hydrated copy can drop the card's
// key from the index while the mounted card stays, so a miss looks the key up in the current view.
function resolveGalleryCardAlbum(albumKey) {
  const key = String(albumKey || '').trim();
  if (!key) return null;
  const indexed = getIndexedAlbum(key);
  if (indexed) return indexed;
  const view = state.view || {};
  for (const groups of [view.primary_artist_groups, view.family_artist_groups, view.artist_groups]) {
    for (const group of Array.isArray(groups) ? groups : []) {
      for (const album of Array.isArray(group?.albums) ? group.albums : []) {
        if (getAlbumRequestKey(album) === key || getAlbumIdentity(album) === key
            || getAlbumCardVersionKey(album) === key) return album;
      }
    }
  }
  return null;
}

var CARD_GALLERY_LAYOUT_CONFIG = Object.freeze({
  mode: 'cards',
  cardMinWidth: 240,
  measuredItemSelector: '.album-card',
  renderAlbumHtml: albumCardHtml,
});

const DEFAULT_GALLERY_SCALE_PERCENT = 100;
const MIN_GALLERY_SCALE_PERCENT = 80;
const MAX_GALLERY_SCALE_PERCENT = 140;

function resolveGalleryScalePercent(value) {
  const numericValue = Number(value);
  if (!Number.isFinite(numericValue)) return DEFAULT_GALLERY_SCALE_PERCENT;
  return Math.min(MAX_GALLERY_SCALE_PERCENT, Math.max(MIN_GALLERY_SCALE_PERCENT, numericValue));
}

function resolveGalleryCardWidth(layoutConfig = CARD_GALLERY_LAYOUT_CONFIG) {
  const baseWidth = Math.max(1, Number(layoutConfig?.cardMinWidth) || 240);
  const scalePercent = resolveGalleryScalePercent(state?.view?.gallery_scale_percent);
  return Math.max(1, Math.round(baseWidth * (scalePercent / 100)));
}

function buildAlbumRowGridTemplate(columns, cardTrackWidth) {
  const safeColumns = Math.max(1, Math.floor(Number(columns) || 1));
  const safeTrackWidth = Math.max(1, Math.floor((Number(cardTrackWidth) || 1) * 1000) / 1000);
  return `repeat(${safeColumns}, minmax(0, ${safeTrackWidth}px))`;
}

const MAX_PRIORITY_VISIBLE_COVER_IMAGES = 4;
const MAX_RETAINED_ALBUM_CARD_NODES = 48;
const MAX_VIRTUAL_GRID_DIAGNOSTIC_EVENTS = 24;

// The calling functions of a rare diagnostic event (FTC-GALLERY-NAV-036), nearest first, without this helper's frames.
function diagnosticCallers() {
  return String(new Error().stack || '').split('\n').slice(3, 9)
    .map(line => line.trim().replace(/^at /, '').replace(/ \(.*\)$/, '')).join(' < ');
}
const VIRTUAL_GRID_SCROLL_RENDER_FALLBACK_MS = 100;
// A wheel's scroll lands a frame or more after its wheel event; a render in between must not revert it.
const VIRTUAL_GRID_WHEEL_SCROLL_WINDOW_MS = 250;
const VIRTUAL_GRID_SCROLL_SETTLE_MS = 96;
// How late the settle timer may fire before a blocked main thread is assumed.
const VIRTUAL_GRID_SCROLL_SETTLE_STALL_MS = 50;
// A full row may shrink cards this far below the selected size to fit one more column.
const MIN_GALLERY_CARD_WIDTH_RATIO = 0.94;

// The desktop artist tree's edge is moving (its fold or expand motion has not settled).
function isArtistTreeTransitioning() {
  return Boolean(document.getElementById('shell-navigation-rail')?.classList?.contains?.('is-transitioning'));
}

// Height changes recorded since the last full layout, as a Fenwick tree over
// section indexes: a row measurement moves every later section in O(log n)
// instead of relaying out the whole loaded gallery.
class VirtualSectionShifts {
  constructor(length) {
    this.length = length;
    this.tree = new Float64Array(length + 1);
    // Height held above the first section, shared by every section's top.
    this.offset = 0;
  }

  add(index, delta) {
    for (let position = index + 1; position <= this.length; position += position & -position) {
      this.tree[position] += delta;
    }
  }

  // Trailing sections can be dropped and appended without a full layout:
  // appended sections start unshifted, so each new node holds only the earlier
  // shifts it covers. Capacity doubles, keeping appends amortized constant.
  resize(length) {
    if (length >= this.tree.length) {
      const grown = new Float64Array(Math.max(length + 1, this.tree.length * 2));
      grown.set(this.tree.subarray(0, this.length + 1));
      this.tree = grown;
    }
    const previousLength = Math.min(this.length, length);
    this.length = length;
    for (let position = previousLength + 1; position <= length; position += 1) {
      this.tree[position] = this.before(position - 1) - this.before(position - (position & -position));
    }
  }

  before(index) {
    let total = 0;
    for (let position = index; position > 0; position -= position & -position) total += this.tree[position];
    return total;
  }
}

// The first row height measured under the current measure keys, if any.
function findMeasuredRowHeight(blockHeights, measureKeys = [], measuredKeys = []) {
  return blockHeights.find((height, index) => {
    const measureKey = String(measureKeys[index] || '');
    return measureKey.startsWith('row:')
      && String(measuredKeys[index] || '') === measureKey
      && Number(height) > 0;
  });
}

// Sections a pinch adds to its layout window in one frame when the viewport outgrows it.
const PINCH_WINDOW_STEP = 4;

const VIRTUAL_SECTION_GEOMETRY = Object.freeze({
  top: {
    configurable: true,
    enumerable: true,
    get() { return this.layoutTop + this.layoutShifts.offset + this.layoutShifts.before(this.layoutIndex); },
  },
  bottom: {
    configurable: true,
    enumerable: true,
    get() { return this.top + this.height; },
  },
});

class VirtualArtistGrid {
  constructor() {
    this.scrollEl = document.getElementById('albums-scroll');
    this.containerEl = document.getElementById('artist-groups');
    this.topSpacerEl = document.getElementById('albums-spacer-top');
    this.bottomSpacerEl = document.getElementById('albums-spacer-bottom');
    this.layoutConfig = CARD_GALLERY_LAYOUT_CONFIG;
    this.columnGap = 14;
    this.rowGap = 14;
    this.sectionHeaderHeight = 42;
    this.showArtistSectionHeaders = true;
    this.sectionMarginBottom = 28;
    this.labelHeight = 40;
    this.subsectionLabelHeight = 26;
    this.collapsedRowHeight = 420;
    this.trackLineHeight = 28;
    this.expandedRowBaseExtra = 30;
    this.expandedTrackCap = 12;
    this.overscanPx = 320;
    this.bufferSections = 1;
    this.bufferSectionsOverride = null;
    this.sections = [];
    this.albumCardNodeCache = new Map();
    this.sectionByKey = new Map();
    this._sectionOccurrences = new Map();
    this._rowLayout = null;
    this._sectionShifts = new VirtualSectionShifts(0);
    this._layoutRowEstimateFromMeasurement = false;
    this._layoutRowEstimateMeasured = false;
    this._leadingExtent = 0;
    this._heldContentBottom = 0;
    this.columns = 1;
    this.cardTrackWidth = CARD_GALLERY_LAYOUT_CONFIG.cardMinWidth;
    this._largestArtistAlbumCount = 0;
    this.lastKey = '';
    this._raf = null;
    this._scrollPageRequestPending = false;
    this._scrollRenderFallbackTimer = 0;
    this._measureRaf = null;
    this._scrollRestoreRaf = null;
    this._stabilizeRaf = null;
    this._albumDetailPrewarmRaf = 0;
    this._albumDetailPrewarmTimeout = 0;
    this._albumDetailPrewarmGeneration = 0;
    this._stabilizeGeneration = 0;
    this._pendingStabilizationScroll = null;
    this._absoluteScrollRestore = null;
    this._activeRenderRafOwner = 0;
    this._activeMeasureRafOwner = 0;
    this._renderGeneration = 0;
    this._preserveExistingChildrenGeneration = -1;
    this._coverLoadGeneration = 0;
    this._familyPrefetchScheduledCoverLoadGeneration = -1;
    this._selectedFamilyCoverUrls = new Set();
    this._selectedFamilyCoverOwner = '';
    this._nextCoverLoadUserActionToken = 0;
    this._activeCoverLoadUserActionTokens = new Set();
    this._activeAlbumCardPointerId = null;
    this._albumCardPointerGestureActive = false;
    this._albumCardPointerReleaseRaf = 0;
    this._deferredPointerGestureRender = null;
    this._measureTimeout = 0;
    this._settleRecheckFrame = 0;
    this._touchScrollGestureActive = false;
    this._touchScrollGestureHadScroll = false;
    this._touchScrollGestureTarget = null;
    this._scrollAnchorVisualPhase = 0;
    this._userScrollIntentGeneration = 0;
    this._restingPlace = null;
    this._wheelIntentAt = -Infinity;
    this._deferredSetGroups = null;
    this._deferredAppends = [];
    this._deferredArtistTreeSettlement = false;
    this._artistTreeReflowAnchor = undefined;
    this._artistTreeFoldAnchor = null;
    this._deferredResizeOptions = null;
    this._resetScrollAfterMeasure = false;
    this.isScrollSettled = true;
    this._diagnosticSequence = 0;
    this.diagnostics = {
      maxEvents: MAX_VIRTUAL_GRID_DIAGNOSTIC_EVENTS,
      events: [],
      // The latest event of each type: a burst can turn the bounded list over before a reader
      // sees a rare event (one entry per event type, a fixed set).
      lastByType: {},
      latestScroll: null,
      latestRender: null,
      latestMeasurement: null,
    };
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = this.diagnostics;
    this.onScroll = this.onScroll.bind(this);
    this.onUserScrollIntent = this.onUserScrollIntent.bind(this);
    this.onTouchScrollEnd = this.onTouchScrollEnd.bind(this);
    this.onResize = this.onResize.bind(this);
    this.onScrollSurfaceResize = this.onScrollSurfaceResize.bind(this);
    this.onArtistTreeToggleStarting = this.onArtistTreeToggleStarting.bind(this);
    this.onArtistTreeSettled = this.onArtistTreeSettled.bind(this);
    this.onPointerDown = this.onPointerDown.bind(this);
    this.onAlbumCardPointerGestureEnd = this.onAlbumCardPointerGestureEnd.bind(this);
    this.scrollEl.addEventListener('scroll', this.onScroll, { passive: true });
    this.scrollEl.addEventListener('wheel', this.onUserScrollIntent, { passive: true });
    this.scrollEl.addEventListener('touchstart', this.onUserScrollIntent, { passive: true });
    this.scrollEl.addEventListener('touchend', this.onTouchScrollEnd, { passive: true });
    this.scrollEl.addEventListener('touchcancel', this.onTouchScrollEnd, { passive: true });
    this.scrollEl.addEventListener('pointerdown', this.onUserScrollIntent, { capture: true });
    if (this.containerEl && typeof this.containerEl.addEventListener === 'function') {
      this.containerEl.addEventListener('pointerdown', this.onPointerDown, { capture: true });
    }
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('pointerup', this.onAlbumCardPointerGestureEnd, { capture: true });
      document.addEventListener('pointercancel', this.onAlbumCardPointerGestureEnd, { capture: true });
      document.addEventListener('touchend', this.onTouchScrollEnd, { passive: true, capture: true });
      document.addEventListener('touchcancel', this.onTouchScrollEnd, { passive: true, capture: true });
    }
    // The gallery's own width, not the window's: DevTools docking, a window resize and a tablet rotation all
    // reach the gallery as a change of its scroll surface.
    if (typeof ResizeObserver === 'function') {
      this._scrollSurfaceResizeObserver = new ResizeObserver(this.onScrollSurfaceResize);
      this._scrollSurfaceResizeObserver.observe(this.scrollEl);
    }
    window.addEventListener('album-haven:artist-tree-toggle-starting', this.onArtistTreeToggleStarting);
    window.addEventListener('album-haven:artist-tree-settled', this.onArtistTreeSettled);
    // The drawer asks before it announces artist-tree-settled (shell-navigation-drawer.js).
    if (typeof setArtistTreeFoldMotionFinisher === 'function') {
      setArtistTreeFoldMotionFinisher(drawn => this.finishArtistTreeFoldMotion(drawn));
    }
  }

  recordDiagnosticEvent(type, details = {}) {
    const epoch = (
      typeof performance !== 'undefined'
      && Number.isFinite(Number(performance.timeOrigin))
      && typeof performance.now === 'function'
    )
      ? Number(performance.timeOrigin) + performance.now()
      : Date.now();
    const event = {
      sequence: ++this._diagnosticSequence,
      type: String(type || 'unknown'),
      renderGeneration: Number(this._renderGeneration || 0),
      scrollTop: Number(this.scrollEl?.scrollTop || 0),
      renderRafOwner: Number(this._activeRenderRafOwner || this._raf || 0),
      measureRafOwner: Number(this._activeMeasureRafOwner || this._measureRaf || 0),
      ...details,
      epoch,
    };
    this.diagnostics.events.push(event);
    this.diagnostics.lastByType[event.type] = event;
    if (this.diagnostics.events.length > this.diagnostics.maxEvents) {
      this.diagnostics.events.splice(0, this.diagnostics.events.length - this.diagnostics.maxEvents);
    }
    return event;
  }

  getLayoutConfig(layoutConfig = null) {
    if (layoutConfig && typeof layoutConfig === 'object') {
      return layoutConfig;
    }
    if (this.layoutConfig && typeof this.layoutConfig === 'object') {
      return this.layoutConfig;
    }
    return CARD_GALLERY_LAYOUT_CONFIG;
  }

  setLayoutConfig(layoutConfig = null) {
    this.layoutConfig = this.getLayoutConfig(layoutConfig);
  }

  destroy() {
    if (this._pinchPreview) {
      if (typeof cancelMobileGalleryPinch === 'function') cancelMobileGalleryPinch();
      this.finishPinchPreview(this.columns, { cancelled: true });
    }
    this._renderGeneration += 1;
    this.scrollEl.removeEventListener('scroll', this.onScroll);
    this.scrollEl.removeEventListener('wheel', this.onUserScrollIntent);
    this.scrollEl.removeEventListener('touchstart', this.onUserScrollIntent);
    this.scrollEl.removeEventListener('touchend', this.onTouchScrollEnd);
    this.scrollEl.removeEventListener('touchcancel', this.onTouchScrollEnd);
    this.scrollEl.removeEventListener('pointerdown', this.onUserScrollIntent, { capture: true });
    if (this.containerEl && typeof this.containerEl.removeEventListener === 'function') {
      this.containerEl.removeEventListener('pointerdown', this.onPointerDown, { capture: true });
    }
    if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
      document.removeEventListener('pointerup', this.onAlbumCardPointerGestureEnd, { capture: true });
      document.removeEventListener('pointercancel', this.onAlbumCardPointerGestureEnd, { capture: true });
      document.removeEventListener('touchend', this.onTouchScrollEnd, { capture: true });
      document.removeEventListener('touchcancel', this.onTouchScrollEnd, { capture: true });
    }
    this.clearTouchScrollGestureTarget();
    this._scrollSurfaceResizeObserver?.disconnect();
    if (this._scrollSurfaceResizeFrame) cancelBrowserAnimationFrame(this._scrollSurfaceResizeFrame);
    this._scrollSurfaceResizeFrame = 0;
    this.cancelScrollResetAtFirstLayout();
    window.removeEventListener('album-haven:artist-tree-toggle-starting', this.onArtistTreeToggleStarting);
    window.removeEventListener('album-haven:artist-tree-settled', this.onArtistTreeSettled);
    if (this._scrollRestoreRaf) {
      cancelBrowserAnimationFrame(this._scrollRestoreRaf);
      this._scrollRestoreRaf = null;
    }
    this.invalidateScrollStabilization();
    if (this._raf) {
      cancelBrowserAnimationFrame(this._raf);
      this._raf = null;
    }
    if (this._scrollRenderFallbackTimer) {
      clearBrowserTimeout(this._scrollRenderFallbackTimer);
      this._scrollRenderFallbackTimer = 0;
    }
    if (this._albumCardPointerReleaseRaf) {
      cancelBrowserAnimationFrame(this._albumCardPointerReleaseRaf);
      this._albumCardPointerReleaseRaf = 0;
    }
    this._albumCardPointerGestureActive = false;
    this._activeAlbumCardPointerId = null;
    this._deferredPointerGestureRender = null;
    this._touchScrollGestureActive = false;
    this._touchScrollGestureHadScroll = false;
    this._deferredSetGroups = null;
    this._deferredAppends = [];
    this._deferredArtistTreeSettlement = false;
    this._artistTreeReflowAnchor = undefined;
    this._artistTreeFoldAnchor = null;
    this._deferredResizeOptions = null;
    if (this._measureRaf) {
      cancelBrowserAnimationFrame(this._measureRaf);
      this._measureRaf = null;
    }
    this.cancelVisibleAlbumDetailPrewarm();
    if (this._measureTimeout) {
      clearBrowserTimeout(this._measureTimeout);
      this._measureTimeout = 0;
    }
    this.cancelSettleRecheck();
    this.resumeSelectedArtistCoverLoadsAfterUserAction(0, { force: true });
    this.albumCardNodeCache.clear();
    if (typeof galleryCoverPreviewCache !== 'undefined' && typeof galleryCoverPreviewCache.destroy === 'function') {
      galleryCoverPreviewCache.destroy();
    }
  }

  cancelVisibleAlbumDetailPrewarm() {
    this._albumDetailPrewarmGeneration += 1;
    if (typeof clearQueuedTrackModalAlbumDetailsPrewarms === 'function') {
      clearQueuedTrackModalAlbumDetailsPrewarms();
    }
    if (this._albumDetailPrewarmRaf) {
      cancelBrowserAnimationFrame(this._albumDetailPrewarmRaf);
      this._albumDetailPrewarmRaf = 0;
    }
    if (this._albumDetailPrewarmTimeout) {
      clearBrowserTimeout(this._albumDetailPrewarmTimeout);
      this._albumDetailPrewarmTimeout = 0;
    }
  }

  scheduleVisibleAlbumDetailPrewarm(rangeKey, scrollTop) {
    this.cancelVisibleAlbumDetailPrewarm();
    if (
      !this.isScrollSettled
      || typeof queueVisibleTrackModalAlbumDetailsPrewarm !== 'function'
    ) {
      return;
    }
    const generation = this._albumDetailPrewarmGeneration;
    const renderGeneration = this._renderGeneration;
    const normalizedScrollTop = Number(scrollTop || 0);
    this._albumDetailPrewarmRaf = scheduleBrowserAnimationFrame(() => {
      if (generation !== this._albumDetailPrewarmGeneration) return;
      this._albumDetailPrewarmRaf = scheduleBrowserAnimationFrame(() => {
        if (generation !== this._albumDetailPrewarmGeneration) return;
        this._albumDetailPrewarmRaf = 0;
        this._albumDetailPrewarmTimeout = scheduleBrowserTimeout(() => {
          this._albumDetailPrewarmTimeout = 0;
          if (
            generation !== this._albumDetailPrewarmGeneration
            || renderGeneration !== this._renderGeneration
            || !this.isScrollSettled
            || this.lastKey !== rangeKey
            || Math.abs(Number(this.scrollEl?.scrollTop || 0) - normalizedScrollTop) > 2
          ) {
            return;
          }
          queueVisibleTrackModalAlbumDetailsPrewarm(this.containerEl, this.scrollEl);
          if (typeof preloadVisibleAlbumDetailsCovers === 'function') {
            preloadVisibleAlbumDetailsCovers(this.containerEl, this.scrollEl);
          }
        }, 250);
      });
    });
  }

  onPointerDown(event) {
    const target = event?.target;
    const closest = typeof target?.closest === 'function'
      ? target.closest('[data-open-tracklist="1"][data-album-key], .album-card, .family-artist-header [data-artist-info-trigger]')
      : null;
    if (!closest) return;
    if (this._albumCardPointerReleaseRaf) {
      cancelBrowserAnimationFrame(this._albumCardPointerReleaseRaf);
      this._albumCardPointerReleaseRaf = 0;
    }
    this._albumCardPointerGestureActive = true;
    this._activeAlbumCardPointerId = Number.isFinite(Number(event?.pointerId))
      ? Number(event.pointerId)
      : null;
  }

  onAlbumCardPointerGestureEnd(event) {
    if (!this._albumCardPointerGestureActive) return;
    const pointerId = Number.isFinite(Number(event?.pointerId)) ? Number(event.pointerId) : null;
    if (
      this._activeAlbumCardPointerId !== null
      && pointerId !== null
      && pointerId !== this._activeAlbumCardPointerId
    ) {
      return;
    }
    this._albumCardPointerGestureActive = false;
    this._activeAlbumCardPointerId = null;
    if (this._albumCardPointerReleaseRaf) return;
    this._albumCardPointerReleaseRaf = scheduleBrowserAnimationFrame(() => {
      this._albumCardPointerReleaseRaf = 0;
      if (this._albumCardPointerGestureActive) return;
      const deferredRender = this._deferredPointerGestureRender;
      this._deferredPointerGestureRender = null;
      if (!deferredRender) return;
      const previousActiveRenderRafOwner = this._activeRenderRafOwner;
      try {
        this._activeRenderRafOwner = Number(deferredRender.renderRafOwner || 0);
        this.render(deferredRender.force, deferredRender.options);
      } finally {
        this._activeRenderRafOwner = previousActiveRenderRafOwner;
      }
      if (Object.prototype.hasOwnProperty.call(deferredRender, 'measurementAnchor')) {
        this.stabilizeScrollAfterMeasurement(deferredRender.measurementAnchor);
      }
    });
  }

  beginPinchPreview({ clientX, clientY, columns }) {
    if (window.innerWidth > 900 || !['cards', 'covers'].includes(
      state?.gallery?.mainState?.view || state?.view?.gallery_display_mode,
    ) || !this.hasMeasurableScrollSurface()) return false;
    if (this._pinchPreview) this.finishPinchPreview(this.columns, { cancelled: true });
    const scrollRect = this.scrollEl.getBoundingClientRect();
    let closest = null, bestDistance = Infinity;
    this.containerEl.querySelectorAll('.album-card__artbox-trigger[data-album-key]').forEach(trigger => {
      const rect = trigger.getBoundingClientRect();
      if (!rect.width || rect.bottom < scrollRect.top || rect.top > scrollRect.bottom) return;
      const distance = Math.hypot(
        clientX - Math.max(rect.left, Math.min(rect.right, clientX)),
        clientY - Math.max(rect.top, Math.min(rect.bottom, clientY)),
      );
      if (distance < bestDistance) { closest = trigger; bestDistance = distance; }
    });
    if (!closest) return false;
    const rect = closest.getBoundingClientRect();
    const cardRect = closest.closest('.album-card').getBoundingClientRect();
    const anchorKey = this.getAlbumCardNodeCacheKey(closest.closest('.album-card'));
    const anchorSectionKey = this.getRenderedSectionOccurrenceKey(closest, this.containerEl);
    const anchorSection = this.sectionByRenderedKey?.get(anchorSectionKey);
    const cardIdentity = closest.closest('.album-card').getAttribute('data-gallery-card-key');
    if (!anchorSection?.group?.albums?.some(album => getAlbumCardNodeIdentity(album) === cardIdentity)) return false;
    let album = {};
    try { album = JSON.parse(closest.getAttribute('data-album') || '{}'); } catch (_error) {}
    const artworkFraction = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
    const anchor = {
      scrollLeft: 0, scrollTop: this.scrollEl.scrollTop,
      albumKey: closest.getAttribute('data-album-key'), albumName: String(album.name || ''),
      albumYear: String(album.year ?? ''), triggerKind: 'artbox', anchorBox: 'trigger',
      sectionOccurrenceKey: this.getRenderedSectionOccurrenceKey(closest, this.containerEl),
      artworkInset: rect.top - cardRect.top, artworkTrim: cardRect.width - rect.height,
      artworkFraction, offsetTop: rect.top + rect.height * artworkFraction - scrollRect.top,
    };
    this.invalidateScrollStabilization({ cancelScrollRestore: true });
    this._pinchSettlementAnchor = null;
    this._pinchPreview = {
      columns, anchor, mode: state?.gallery?.mainState?.view || state?.view?.gallery_display_mode,
      anchorKey, sectionByKey: new Map([[anchorSectionKey, anchorSection]]),
      blocksByColumns: new Map(),
      styles: new Map(), added: [], cards: new Map(), bodyHeights: new Map(), inlineMargins: new Map(),
      headerHeights: new Map(), frame: 0, density: columns, prepared: false,
    };
    return true;
  }

  // Preview layout uses the same section/subgroup order as settled virtualization, for the
  // sections [start, end) from `origin`. Only the swept viewport union is mounted; these maps
  // contain geometry, not DOM.
  buildPinchLayout(columns, preview, start = 0, end = this.sections.length, origin = 0,
    cardWidth = this.pinchCardWidth(columns)) {
    const cards = new Map(), sections = new Map();
    if (!preview.blocksByColumns.has(columns)) preview.blocksByColumns.set(columns, new Map());
    const blocksBySection = preview.blocksByColumns.get(columns);
    let top = origin;
    for (let index = start; index < end; index += 1) {
      const section = this.sections[index];
      const key = this.getRenderedSectionKey(section);
      const layout = { top, height: this.labelHeight, labels: [] };
      sections.set(key, layout);
      if (section.kind === 'label') {
        const label = this.pinchLabelBox(preview, key, section);
        // Only a label that starts the gallery keeps its top margin; below a section it folds into that section's.
        layout.inset = index === 0 ? label.marginTop : 0;
        layout.height = layout.inset + label.height;
        top += layout.height;
        continue;
      }
      const headerHeight = preview.headerHeights.get(key) ?? this.sectionHeaderHeight;
      let y = top + headerHeight;
      if (!blocksBySection.has(section)) blocksBySection.set(section, this.getBlocksForSection(section, columns));
      const blocks = blocksBySection.get(section);
      blocks.forEach((block, blockIndex) => {
        if (block.kind === 'subheading') {
          layout.labels.push(y);
          y += this.subsectionLabelHeight;
        } else {
          const row = block.albums;
          const inset = 0;
          const modeledRow = { top: y, height: cardWidth, keys: [], bodyHeights: [] };
          row.forEach((album, index) => {
            const cardKey = `${key}\u0000${getAlbumCardNodeIdentity(album)}`;
            const bodyHeight = preview.mode === 'covers' ? 0 : preview.bodyHeights.get(cardKey) ?? 108;
            const height = cardWidth + bodyHeight;
            modeledRow.height = Math.max(modeledRow.height, height);
            modeledRow.keys.push(cardKey);
            modeledRow.bodyHeights.push(bodyHeight);
            cards.set(cardKey, { x: inset + index * (cardWidth + this.columnGap), y,
              width: cardWidth, height, sectionKey: key, album, row: modeledRow });
          });
          y += modeledRow.height;
        }
        if (blockIndex < blocks.length - 1) y += this.rowGap;
      });
      layout.height = y - top + this.sectionMarginBottom;
      top += layout.height;
    }
    return { cards, sections, height: top };
  }

  pinchCardWidth(columns, width = Math.max(1, this.scrollEl.clientWidth - 4)) {
    return Math.floor((width - (columns - 1) * this.columnGap) / columns);
  }

  // The layouts a preview moves between: a pinch's 1-, 2- and 3-column layouts at the gallery width, or an
  // artist-tree fold's current and final layouts, each at its own gallery width.
  pinchEndpoints(preview) {
    if (!preview.endpoints) {
      const width = Math.max(1, this.scrollEl.clientWidth - 4);
      preview.endpoints = [1, 2, 3].map(columns => ({ columns, width, cardWidth: this.pinchCardWidth(columns, width) }));
    }
    return preview.endpoints;
  }

  buildPinchEndpointLayout(endpoint, preview, start, end, origin = 0) {
    return this.buildPinchLayout(endpoint.columns, preview, start, end, origin, endpoint.cardWidth);
  }

  // The two endpoints drawn and how far the preview is between them: a pinch by its density (1-3 columns),
  // a fold by its progress (0-1).
  pinchStops(preview) {
    const position = Number.isFinite(preview.progress) ? preview.progress : preview.density - 1;
    const low = Math.floor(position);
    return { low, high: Math.ceil(position), progress: position - low };
  }

  pinchSection(preview, key) {
    return preview.sectionByKey.get(key) ?? this.sectionByRenderedKey?.get(key);
  }

  // placeSection keeps each loaded section's index.
  pinchSectionIndex(section) {
    const index = section?.layoutIndex;
    return this.sections[index] === section ? index : this.sections.indexOf(section);
  }

  // A pinch lays out a window of sections around the touched card instead of the loaded library:
  // grown, one section at a time, until every column count keeps the viewport, the overscan and a
  // slack for measured card bodies inside it, and every mounted section. Its cost follows the
  // viewport, not the number of loaded artists.
  openPinchWindow(preview, mountedIndexes = []) {
    const { anchor } = preview;
    const anchorIndex = this.pinchSectionIndex(this.pinchSection(preview, preview.anchorKey.split('\u0000')[0]));
    const lowest = Math.min(anchorIndex, ...mountedIndexes), highest = Math.max(anchorIndex, ...mountedIndexes);
    const atTop = anchor.scrollTop <= 1, slack = 2 * this.overscanPx;
    const height = (index, endpoint) => this.buildPinchEndpointLayout(endpoint, preview, index, index + 1).height;
    // Per endpoint: the content above and below the anchored artwork point, inside the window.
    const extents = this.pinchEndpoints(preview).map(endpoint => {
      const layout = this.buildPinchEndpointLayout(endpoint, preview, anchorIndex, anchorIndex + 1);
      const point = layout.cards.get(preview.anchorKey);
      const y = point.y + anchor.artworkInset + (point.width - anchor.artworkTrim) * anchor.artworkFraction;
      return { endpoint, above: y, below: layout.height - y };
    });
    const shortest = side => Math.min(...extents.map(extent => extent[side]));
    let start = anchorIndex, end = anchorIndex + 1;
    // At the top the window starts at the first section, as the preview keeps scrollTop at 0.
    while (start > 0 && (atTop || start > lowest || shortest('above') < anchor.offsetTop + slack)) {
      start -= 1;
      extents.forEach(extent => { extent.above += height(start, extent.endpoint); });
    }
    const belowNeeded = this.scrollEl.clientHeight - (atTop ? 0 : anchor.offsetTop) + slack;
    while (end < this.sections.length && (end <= highest
      || Math.min(...extents.map(extent => extent.below + (atTop ? extent.above : 0))) < belowNeeded)) {
      extents.forEach(extent => { extent.below += height(end, extent.endpoint); });
      end += 1;
    }
    preview.window = { start, end };
  }

  // Window layouts in settled coordinates: the window starts at its first section's settled top
  // and content after it keeps its settled extent, so the scroll height and every label outside
  // the window stay ordered.
  layoutPinchWindow(preview) {
    const { start, end } = preview.window;
    const base = Number(this.sections[0].top || 0);
    const settledTop = index => (index < this.sections.length
      ? Number(this.sections[index].top || 0) : Number(this.totalHeight || 0)) - base;
    const origin = start ? settledTop(start) : 0;
    const settledEnd = end < this.sections.length ? settledTop(end) : 0;
    const trailing = end < this.sections.length ? Math.max(0, settledTop(this.sections.length) - settledEnd) : 0;
    preview.layouts = this.pinchEndpoints(preview).map(endpoint => {
      const layout = this.buildPinchEndpointLayout(endpoint, preview, start, end, origin);
      return { ...layout, bottom: layout.height, height: layout.height + trailing, base, origin, settledEnd };
    });
  }

  // The Family label's place in the settled flow (owner 2026-12-11): its box and the margin under it, and its top
  // margin. Read once from the rendered label, which is shorter than the modeled labelHeight, so the preview keeps
  // the settled distance from the label to the artist under it. A window whose label is not mounted renders one for
  // the reading, before any label is placed.
  pinchLabelBox(preview, key, section) {
    if (!preview.labelBox) {
      const mounted = preview.sections?.get(key);
      const node = mounted || this.createRenderedSectionNode({ key, html: this.renderSection(section, 0, 0) });
      if (!mounted) this.containerEl.appendChild(node);
      const style = window.getComputedStyle(node);
      preview.labelBox = {
        height: node.getBoundingClientRect().height + (Number.parseFloat(style.marginBottom) || 0),
        marginTop: Number.parseFloat(style.marginTop) || 0,
      };
      if (!mounted) node.remove();
    }
    return preview.labelBox;
  }

  // A header or label keeps the indent its stylesheet gives it (owner 2026-12-11: Featured On sits 28px in) and the
  // top margin it has in the settled flow, so only its top follows the motion. The Family label's top margin is
  // its modeled inset instead.
  placePinchBlock(preview, node, top, width, { foldsTopMargin = false } = {}) {
    if (!preview.inlineMargins.has(node)) {
      const style = window.getComputedStyle(node);
      preview.inlineMargins.set(node, (Number.parseFloat(style.marginLeft) || 0) + (Number.parseFloat(style.marginRight) || 0));
    }
    this.setPinchStyle(node, { position: 'absolute', top: `${top}px`, left: '0',
      width: `${width - preview.inlineMargins.get(node)}px`, ...(foldsTopMargin ? { marginTop: '0' } : {}) });
  }

  setPinchStyle(node, values) {
    const preview = this._pinchPreview;
    if (!preview.styles.has(node)) preview.styles.set(node, node.getAttribute('style'));
    Object.assign(node.style, values);
  }

  preparePinchPreview(preview) {
    const mountedSections = new Map();
    Array.from(this.containerEl.children).forEach(node => {
      const key = node.getAttribute('data-virtual-section-key');
      if (!key) return;
      mountedSections.set(key, node);
      const rows = node.querySelector('.artist-rows');
      if (rows) preview.headerHeights.set(key, rows.getBoundingClientRect().top - node.getBoundingClientRect().top);
      node.querySelectorAll('.album-card').forEach(card => {
        const cardKey = this.getAlbumCardNodeCacheKey(card);
        preview.cards.set(cardKey, card);
        const rect = card.getBoundingClientRect();
        preview.bodyHeights.set(cardKey, Math.max(0, rect.height - rect.width));
      });
    });
    preview.sections = mountedSections;
    this.openPinchWindow(preview, Array.from(mountedSections.keys(),
      key => this.pinchSectionIndex(this.pinchSection(preview, key))).filter(index => index >= 0));
    this.layoutPinchWindow(preview);
    this.mountPinchWindow(preview);
    this.setPinchStyle(this.containerEl, { position: 'relative', height: `${this.totalHeight}px` });
    this.setPinchStyle(this.topSpacerEl, { height: '0px' });
    this.setPinchStyle(this.bottomSpacerEl, { height: '0px' });
    this.setPinchStyle(this.scrollEl, { overflowX: 'hidden' });
    // Where the moving cards are laid out from, read off the anchored card itself while it sits at top 0
    // (mountPinchWindow), not the gallery's own box (owner 2026-12-12, Sandbox1): any offset between the two moved
    // every card 2px when the preview took over from the settled gallery, and back when it handed over.
    const origin = preview.cards.get(preview.anchorKey) || this.containerEl;
    preview.contentOffset = origin.getBoundingClientRect().top
      + this.scrollEl.scrollTop - this.scrollEl.getBoundingClientRect().top;
    this.containerEl.setAttribute('data-mobile-pinch-preview', 'true');
    preview.prepared = true;
  }

  // Mounts the window's cards and labels that any column count brings into the swept viewport.
  // Repeatable: a window extension mounts only what is new.
  mountPinchWindow(preview) {
    const mountedSections = preview.sections;
    const endpoints = preview.layouts;
    const offsets = endpoints.map(layout => {
      const point = layout.cards.get(preview.anchorKey);
      return preview.anchor.scrollTop <= 1 ? 0
        : Math.max(0, point.y + preview.anchor.artworkInset
          + (point.width - preview.anchor.artworkTrim) * preview.anchor.artworkFraction - preview.anchor.offsetTop);
    });
    const minY = -this.overscanPx, maxY = this.scrollEl.clientHeight + this.overscanPx;
    const required = new Map();
    endpoints[0].cards.forEach((point, key) => {
      const positions = endpoints.map((layout, index) => {
        const candidate = layout.cards.get(key);
        return { top: candidate.y - offsets[index], bottom: candidate.y + candidate.height - offsets[index] };
      });
      if (Math.min(...positions.map(position => position.top)) <= maxY
        && Math.max(...positions.map(position => position.bottom)) >= minY) required.set(key, point);
    });
    const renderAlbumHtml = this.getLayoutConfig().renderAlbumHtml || albumCardHtml;
    required.forEach((point, key) => {
      if (preview.cards.has(key)) return;
      let sectionNode = mountedSections.get(point.sectionKey);
      if (!sectionNode) {
        const section = this.pinchSection(preview, point.sectionKey);
        sectionNode = this.createRenderedSectionNode({ key: point.sectionKey,
          html: this.renderSection({ ...section, blocksData: [], blockOffsets: [], blockHeights: [] }, 0, 0) });
        this.containerEl.appendChild(sectionNode);
        preview.added.push(sectionNode);
        mountedSections.set(point.sectionKey, sectionNode);
      }
      const row = document.createElement('div');
      row.className = 'album-row';
      row.innerHTML = renderAlbumHtml(point.album, { coverPriority: 'near', displayMode: preview.mode });
      sectionNode.querySelector('.artist-rows').appendChild(row);
      preview.added.push(row);
      preview.cards.set(key, row.firstElementChild);
    });
    for (let index = preview.window.start; index < preview.window.end; index += 1) {
      const section = this.sections[index];
      const key = this.getRenderedSectionKey(section);
      if (section.kind !== 'label' || mountedSections.has(key)) continue;
      const positions = endpoints.map((layout, column) => layout.sections.get(key).top - offsets[column]);
      if (Math.min(...positions) > maxY || Math.max(...positions) + this.labelHeight < minY) continue;
      const node = this.createRenderedSectionNode({ key, html: this.renderSection(section, 0, 0) });
      this.containerEl.appendChild(node);
      preview.added.push(node);
      mountedSections.set(key, node);
    }
    // Preserve every touched card, row and section ancestor. Only their temporary
    // geometry changes; normal patching/reparenting resumes after the last lift.
    mountedSections.forEach((node, key) => {
      const section = this.pinchSection(preview, key);
      if (!section || section.kind === 'label') return;
      const mountedHeadings = new Set([...node.querySelectorAll('.artist-subsection-label')].map(label => label.dataset.heading));
      section.blocksData.forEach(block => {
        if (block.kind !== 'subheading' || mountedHeadings.has(String(block.heading))) return;
        const positions = endpoints.map((layout, column) => layout.sections.get(key).labels[block.heading] - offsets[column]);
        if (Math.min(...positions) > maxY || Math.max(...positions) + this.subsectionLabelHeight < minY) return;
        const labelSection = { ...section, blocksData: [block], blockOffsets: [0],
          blockHeights: [this.subsectionLabelHeight], blocksHeight: this.subsectionLabelHeight };
        const label = this.createRenderedSectionNode({ key,
          html: this.renderSection(labelSection, 0, this.totalHeight) }).querySelector('.artist-subsection-label');
        node.querySelector('.artist-rows').appendChild(label);
        preview.added.push(label);
      });
      this.setPinchStyle(node, { display: 'contents' });
      node.querySelectorAll('.artist-rows, .album-row').forEach(row => this.setPinchStyle(row, { display: 'contents' }));
      node.querySelectorAll('.artist-rows-spacer').forEach(spacer => this.setPinchStyle(spacer, { display: 'none' }));
    });
    // Cards move by left/top, not a transform, and are never promoted to their own layer (owner 2026-12-11): a
    // translated or promoted card is painted at fractional device-pixel offsets, which softens its cover and
    // fades its 1px frame. A laid-out box is painted on whole device pixels, exactly as the settled gallery.
    preview.cards.forEach(card => this.setPinchStyle(card, {
      position: 'absolute', top: '0', left: '0', height: 'auto', minHeight: '0',
      maxWidth: 'none', margin: '0', transition: 'none',
    }));
    this.activateGalleryCoverImages(this.containerEl);
  }

  updatePinchPreview(density) {
    const preview = this._pinchPreview;
    if (!preview || !Number.isFinite(density)) return;
    preview.density = Math.max(1, Math.min(3, density));
    if (preview.frame) return;
    preview.frame = scheduleBrowserAnimationFrame(() => {
      preview.frame = 0;
      if (this._pinchPreview !== preview) return;
      if (!preview.prepared) this.preparePinchPreview(preview);
      this.drawPinchPreview(preview);
    });
  }

  adjustPinchLayout(layout, preview) {
    const rows = new Set();
    preview.cards.forEach((_card, key) => {
      const point = layout.cards.get(key);
      if (point) rows.add(point.row);
    });
    // Each changed row contributes a prefix delta to later content. Build this
    // small index from the mounted union, never scan the inventory on a frame.
    // A row is as tall as its tallest card, as in the settled grid: its body is the tallest body in it.
    const rowBodies = new Map();
    const changes = Array.from(rows, (row) => {
      const body = Math.max(...row.keys.map((key, index) => (
        preview.mode === 'covers' ? 0 : preview.bodyHeights.get(key) ?? row.bodyHeights[index]
      )));
      rowBodies.set(row, body);
      return { end: row.top + row.height, delta: body - Math.max(...row.bodyHeights) };
    }).sort((a, b) => a.end - b.end);
    let totalDelta = 0;
    changes.forEach(change => { totalDelta += change.delta; change.prefix = totalDelta; });
    const shift = y => {
      let lo = 0, hi = changes.length;
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (changes[mid].end <= y) lo = mid + 1;
        else hi = mid;
      }
      return lo ? changes[lo - 1].prefix : 0;
    };
    const bottom = layout.bottom + totalDelta;
    return {
      height: layout.height + totalDelta,
      bottom,
      point(key) {
        const point = layout.cards.get(key);
        return point ? { ...point, y: point.y + shift(point.y), rowBody: rowBodies.get(point.row) } : null;
      },
      section: (key) => {
        const section = layout.sections.get(key);
        if (section) return { ...section, top: section.top + shift(section.top), labels: section.labels.map(y => y + shift(y)) };
        // Outside the window: its settled place, moved by the window's growth when it follows the window.
        const settled = this.pinchSection(preview, key);
        if (!settled) return null;
        const top = Number(settled.top || 0) - layout.base;
        return { top: top < layout.origin ? top : top + bottom - layout.settledEnd, labels: [] };
      },
    };
  }

  // A gesture whose measured cards push the viewport past the window grows it by a few sections
  // per frame, on the side that needs them.
  extendPinchWindow(preview, a, b, progress, anchorY) {
    const { window: range, anchor } = preview;
    const top = anchor.scrollTop <= 1 ? 0 : anchorY - anchor.offsetTop;
    const needAbove = range.start > 0 && preview.layouts[0].origin > top - this.overscanPx;
    const needBelow = range.end < this.sections.length
      && a.bottom + (b.bottom - a.bottom) * progress < top + this.scrollEl.clientHeight + this.overscanPx;
    if (!needAbove && !needBelow) return false;
    if (needAbove) range.start = Math.max(0, range.start - PINCH_WINDOW_STEP);
    if (needBelow) range.end = Math.min(this.sections.length, range.end + PINCH_WINDOW_STEP);
    this.layoutPinchWindow(preview);
    this.mountPinchWindow(preview);
    return true;
  }

  drawPinchPreview(preview) {
    const { low, high, progress } = this.pinchStops(preview);
    const mix = (a, b) => a + (b - a) * progress;
    const endpoints = this.pinchEndpoints(preview);
    const width = mix(endpoints[low].width, endpoints[high].width);
    const currentWidth = mix(endpoints[low].cardWidth, endpoints[high].cardWidth);
    // Batch width writes before reading natural heights: wrapped titles, rating
    // and metadata rows can change height as a card crosses a container query.
    // A card's natural height is read with its row height released.
    preview.cards.forEach((card) => { card.style.width = `${currentWidth}px`; card.style.height = 'auto'; });
    preview.cards.forEach((card, key) => {
      preview.bodyHeights.set(key, Math.max(0, card.getBoundingClientRect().height - currentWidth));
    });
    if (!preview.layouts) {
      if (!preview.window) this.openPinchWindow(preview);
      this.layoutPinchWindow(preview);
    }
    const anchorY = (a, b) => mix(a.point(preview.anchorKey).y, b.point(preview.anchorKey).y) + preview.anchor.artworkInset
      + (currentWidth - preview.anchor.artworkTrim) * preview.anchor.artworkFraction;
    let a = this.adjustPinchLayout(preview.layouts[low], preview);
    let b = high === low ? a : this.adjustPinchLayout(preview.layouts[high], preview);
    if (this.extendPinchWindow(preview, a, b, progress, anchorY(a, b))) {
      preview.cards.forEach(card => { card.style.width = `${currentWidth}px`; });
      a = this.adjustPinchLayout(preview.layouts[low], preview);
      b = high === low ? a : this.adjustPinchLayout(preview.layouts[high], preview);
    }
    // The scroll offset that holds the anchored artwork point under the finger. The browser keeps a whole-pixel
    // scroll offset, so the preview sets the rounded one and moves its whole stack by the remainder: the anchor
    // lands on its point, not up to half a pixel off, and every card keeps its place relative to the others.
    // A fold that resumes its sequence's anchor (resumeArtistTreeFoldAnchor) moves it from where it sits to its
    // place in the sequence over the motion.
    const { offsetTop, startOffsetTop = offsetTop } = preview.anchor;
    const heldTop = preview.fold ? startOffsetTop + (offsetTop - startOffsetTop) * preview.progress : offsetTop;
    const target = preview.anchor.scrollTop <= 1 ? 0
      : Math.max(0, Number(preview.contentOffset || 0) + anchorY(a, b) - heldTop);
    const scrollTop = Math.round(target);
    // A fold's last frames hand the remainder back to the whole-pixel offset the settled gallery takes.
    const shift = (scrollTop - target) * (preview.fold?.shiftScale ?? 1);
    preview.shift = shift;
    preview.contextLayout = { a, b, progress };
    preview.cards.forEach((card, key) => {
      const first = a.point(key), second = b.point(key);
      if (!first || !second) return;
      card.style.left = `${mix(first.x, second.x)}px`;
      card.style.top = `${mix(first.y, second.y) + shift}px`;
      // Every card takes its row's height (owner 2026-12-11), as the settled grid stretches it: a card does not
      // shrink to its own content beside a taller neighbour. Between two layouts it moves between their rows.
      if (preview.mode !== 'covers') card.style.height = `${currentWidth + mix(first.rowBody, second.rowBody)}px`;
    });
    preview.sections.forEach((node, key) => {
      const first = a.section(key), second = b.section(key);
      if (!first || !second) return;
      const section = this.pinchSection(preview, key);
      const header = section.kind === 'label' ? node : node.querySelector(':scope > :not(.artist-rows)');
      if (header) {
        this.placePinchBlock(preview, header, mix(first.top, second.top) + (first.inset || 0) + shift, width,
          { foldsTopMargin: section.kind === 'label' });
      }
      node.querySelectorAll('.artist-subsection-label').forEach(label => {
        const index = Number(label.dataset.heading);
        this.placePinchBlock(preview, label, mix(first.labels[index], second.labels[index]) + shift, width);
      });
    });
    this.containerEl.style.height = `${mix(a.height, b.height) + shift}px`;
    this.scrollEl.scrollTop = scrollTop;
    this.scrollEl.scrollLeft = 0;
    // A fold's first draw, before the browser paints it, checks where the anchored card landed (owner 2026-12-12,
    // Sandbox1: its origin measured 2px from where it was drawn, which moved every card up at the click and back at
    // the settle). Any error is taken out of the origin and the frame is drawn again in the same task.
    if (preview.fold && !preview.originChecked) {
      preview.originChecked = true;
      const anchorCard = preview.cards.get(preview.anchorKey);
      // A scroll offset the browser clamped is not an origin error.
      const error = anchorCard && preview.anchor.scrollTop > 1 && this.scrollEl.scrollTop === scrollTop
        ?anchorCard.getBoundingClientRect().top - this.scrollEl.getBoundingClientRect().top - heldTop
        : 0;
      if (Math.abs(error) > 0.01) {
        preview.contentOffset = Number(preview.contentOffset || 0) + error;
        this.drawPinchPreview(preview);
        return;
      }
    }
    this.primeVisibleCoverImages();
  }

  // Sticky header context during a pinch. Every artist label the viewport can show, mounted or not, comes
  // from the same modeled window layout that places the cards; settled positions belong to the old column
  // count and would name artists far below the anchored cover once the content grows. Labels outside the
  // window keep their settled order around it.
  pinchContextLabelBottom(section) {
    if (!section || section.kind === 'label') return null;
    const top = this.pinchContextTop(section);
    if (top === null) return null;
    return top + (this._pinchPreview.headerHeights.get(this.getRenderedSectionKey(section)) ?? this.sectionHeaderHeight);
  }

  pinchContextTop(section) {
    const preview = this._pinchPreview;
    const model = preview?.contextLayout;
    if (!model || !section) return null;
    const key = this.getRenderedSectionKey(section);
    const first = model.a.section(key), second = model.b.section(key);
    if (!first || !second) return null;
    return Number(preview.contentOffset || 0) + first.top + (second.top - first.top) * model.progress;
  }

  finishPinchPreview(_columns, { cancelled = false } = {}) {
    const preview = this._pinchPreview;
    if (!preview) return null;
    if (preview.frame) cancelBrowserAnimationFrame(preview.frame);
    this._pinchPreview = null;
    preview.styles.forEach((style, node) => {
      if (style === null) node.removeAttribute('style');
      else node.setAttribute('style', style);
    });
    preview.added.forEach(node => node.remove());
    this.containerEl.removeAttribute('data-mobile-pinch-preview');
    this.scrollEl.scrollTop = preview.anchor.scrollTop;
    this.scrollEl.scrollLeft = 0;
    this.clearTouchScrollGestureTarget();
    this._touchScrollGestureActive = false;
    this._touchScrollGestureHadScroll = false;
    this._albumCardPointerGestureActive = false;
    this._activeAlbumCardPointerId = null;
    if (this._albumCardPointerReleaseRaf) cancelBrowserAnimationFrame(this._albumCardPointerReleaseRaf);
    this._albumCardPointerReleaseRaf = 0;
    this._deferredPointerGestureRender = null;
    this.lastKey = '';
    this.scheduleSettledMeasurement();
    // A fold that ends before its last frame still lets the drawer announce the settle it waits for.
    const drawn = preview.fold?.tail?.drawn;
    if (drawn) {
      preview.fold.tail.drawn = null;
      drawn();
    }
    return cancelled ? null : preview.anchor;
  }

  suspendSelectedArtistCoverLoadsForUserAction() {
    if (typeof galleryCoverLoadScheduler === 'undefined') return 0;
    this._nextCoverLoadUserActionToken += 1;
    const token = this._nextCoverLoadUserActionToken;
    const shouldSuspendScheduler = this._activeCoverLoadUserActionTokens.size === 0;
    this._activeCoverLoadUserActionTokens.add(token);
    if (shouldSuspendScheduler) {
      galleryCoverLoadScheduler.suspend?.('utility-modal-preemption');
    }
    return token;
  }

  resumeSelectedArtistCoverLoadsAfterUserAction(token = 0, options = {}) {
    const force = options?.force === true;
    const normalizedToken = Number(token);
    if (!force && (!normalizedToken || !this._activeCoverLoadUserActionTokens.has(normalizedToken))) {
      return false;
    }
    if (!force && (this._raf || this._measureRaf || this._measureTimeout || this._stabilizeRaf)) {
      scheduleBrowserAnimationFrame(() => {
        this.resumeSelectedArtistCoverLoadsAfterUserAction(normalizedToken);
      });
      return true;
    }
    if (!this._activeCoverLoadUserActionTokens.size) return false;
    if (force) {
      this._activeCoverLoadUserActionTokens.clear();
    } else {
      this._activeCoverLoadUserActionTokens.delete(normalizedToken);
    }
    if (this._activeCoverLoadUserActionTokens.size) return true;
    if (
      typeof galleryCoverLoadScheduler !== 'undefined'
      && typeof galleryCoverLoadScheduler.resume === 'function'
    ) {
      galleryCoverLoadScheduler.resume();
    }
    return true;
  }

  captureScrollAnchor(options = {}) {
    if (!this.scrollEl || !this.containerEl) return null;
    const scrollLeft = Number(this.scrollEl.scrollLeft || 0);
    const scrollTop = Number(this.scrollEl.scrollTop || 0);
    const scrollRect = typeof this.scrollEl.getBoundingClientRect === 'function'
      ? this.scrollEl.getBoundingClientRect()
      : null;
    // Scan Page keeps this gallery mounted while hidden. Its zero-size cards
    // have no usable viewport offsets; retain the absolute position instead.
    if (!scrollRect || scrollRect.width === 0 || scrollRect.height === 0) {
      return { scrollLeft, scrollTop };
    }
    const cardTriggers = Array.from(this.containerEl.querySelectorAll('[data-open-tracklist="1"][data-album-key]'));
    const anchorCardTrigger = cardTriggers.find((element) => {
      const visibleElement = options.requireVisibleTrigger
        ? element
        : element.closest?.('.album-card') || element;
      return visibleElement.getBoundingClientRect().bottom >= scrollRect.top + 1;
    }) || cardTriggers[0] || null;
    if (anchorCardTrigger instanceof HTMLElement) {
      const anchorCard = anchorCardTrigger.closest?.('.album-card');
      const anchorRect = (anchorCard || anchorCardTrigger).getBoundingClientRect();
      let albumName = '';
      let albumYear = '';
      try {
        const album = JSON.parse(anchorCardTrigger.getAttribute('data-album') || '{}');
        albumName = String(album?.name || '');
        albumYear = String(album?.year ?? '');
      } catch (_error) {
        albumName = '';
        albumYear = '';
      }
      return {
        scrollLeft,
        scrollTop,
        albumKey: String(anchorCardTrigger.getAttribute('data-album-key') || ''),
        albumName,
        albumYear,
        triggerKind: anchorCardTrigger.matches?.('.album-card__artbox-trigger') ? 'artbox' : 'title',
        anchorBox: anchorCard ? 'card' : 'trigger',
        sectionOccurrenceKey: this.getRenderedSectionOccurrenceKey(anchorCardTrigger, this.containerEl),
        offsetTop: anchorRect.top - scrollRect.top,
        ...(options.asShareOfCard ? this.cardShareAbove(anchorRect, scrollRect) : {}),
      };
    }
    const rows = Array.from(this.containerEl.querySelectorAll('.album-row[data-section-key][data-block-index]'));
    const anchorRow = rows.find((rowEl) => rowEl.getBoundingClientRect().bottom >= scrollRect.top + 1) || rows[0] || null;
    if (!(anchorRow instanceof HTMLElement)) {
      return { scrollLeft, scrollTop };
    }
    const anchorRect = anchorRow.getBoundingClientRect();
    return {
      scrollLeft,
      scrollTop,
      sectionKey: String(anchorRow.getAttribute('data-section-key') || ''),
      blockIndex: String(anchorRow.getAttribute('data-block-index') || ''),
      offsetTop: anchorRect.top - scrollRect.top,
    };
  }

  // How much of a card is above the gallery's top as a share of its height: cards of another size keep the share,
  // where the same distance could take the whole card out of sight.
  cardShareAbove(cardRect, scrollRect) {
    const above = scrollRect.top - cardRect.top;
    const height = cardRect.bottom - cardRect.top;
    return above > 0 && height > 0 ? { artworkFraction: above / height, offsetTop: 0 } : { artworkFraction: 0 };
  }

  // The place the gallery came to rest at, read once after a scroll and kept until the next, or until the app itself
  // brings the gallery to another (an album page closed, a place in the history). A change between the
  // wide and the phone layout has already given the cards their new size when scripts hear of it: read then, the
  // place is another album's.
  keepRestingPlace() {
    if (!(this.scrollEl?.scrollTop > 0) || this.isAtRestingPlace()) return;
    const place = this.captureScrollAnchor({ asShareOfCard: true });
    if (place?.albumKey) this._restingPlace = place;
  }

  // The kept card is still the one across the gallery's top edge, or first below it. A hidden gallery has not moved.
  isAtRestingPlace() {
    const place = this._restingPlace;
    if (!place) return false;
    const { top, height } = this.scrollEl.getBoundingClientRect();
    if (!height) return true;
    const card = this.anchoredCard(place)?.getBoundingClientRect();
    return Boolean(card) && card.bottom >= top + 1 && card.top <= top + place.offsetTop + 2;
  }

  // None once the album has left its section: the change of layout then follows what stands at the top.
  getRestingPlace() {
    const place = this._restingPlace;
    const albums = place && this.sectionByRenderedKey?.get(place.sectionOccurrenceKey)?.group?.albums;
    return albums?.some(album => getAlbumRequestKey(album) === place.albumKey || getAlbumIdentity(album) === place.albumKey)
      ? place : null;
  }

  applyScrollAnchorVisualPhase(nextPhase) {
    const normalizedPhase = Math.round((Number(nextPhase) || 0) * 64) / 64;
    this._scrollAnchorVisualPhase = normalizedPhase;
    this.containerEl.style.translate = normalizedPhase ? `0 ${normalizedPhase}px` : '';
  }

  // The visual phase makes up only for the subpixels the browser rounds off a scroll position. A target outside the
  // scroll range (a pinch's focal point, or an anchor near the end while the rows are shorter than their estimates)
  // is brought inside it first: booked as a phase, the unreachable rest shifted the whole gallery away from its
  // modeled place, and the rows on screen were not the rows drawn (a return to a series' end left its last row blank).
  applyAnchoredScrollTop(requestedScrollTop) {
    if (Number.isFinite(this.scrollEl.scrollHeight) && Number.isFinite(this.scrollEl.clientHeight)) {
      const maximumScrollTop = Math.max(0, this.scrollEl.scrollHeight - this.scrollEl.clientHeight);
      requestedScrollTop = Math.max(0, Math.min(maximumScrollTop, requestedScrollTop));
    }
    const previousScrollTop = Number(this.scrollEl.scrollTop || 0);
    const requestedScrollDelta = Number(requestedScrollTop || 0) - previousScrollTop;
    this.scrollEl.scrollTop = requestedScrollTop;
    const appliedScrollDelta = Number(this.scrollEl.scrollTop || 0) - previousScrollTop;
    this.applyScrollAnchorVisualPhase(
      Number(this._scrollAnchorVisualPhase || 0) + appliedScrollDelta - requestedScrollDelta,
    );
  }

  getUserScrollIntentGeneration() {
    return this._userScrollIntentGeneration;
  }

  // A restore that moves the gallery is logged with where it moved from and the anchor it followed: a settle once
  // restored an anchor thousands of pixels back with no input (FTC-GALLERY-NAV-036).
  // It also names its caller, the visual phase before and after, and the anchor section's modeled top, so a restore
  // that followed a card the DOM showed away from its modeled place says so.
  restoreScrollAnchor(anchor) {
    const from = Number(this.scrollEl?.scrollTop || 0);
    const phaseBefore = Number(this._scrollAnchorVisualPhase || 0);
    this.restoreScrollAnchorPosition(anchor);
    if (!this.scrollEl || !anchor || Math.abs(Number(this.scrollEl.scrollTop || 0) - from) <= 1) return;
    const sectionOccurrenceKey = String(anchor.sectionOccurrenceKey || anchor.sectionKey || '');
    this.recordDiagnosticEvent('scroll-anchor-restored', {
      from,
      albumKey: String(anchor.albumKey || ''),
      sectionOccurrenceKey,
      offsetTop: Number(anchor.offsetTop || 0),
      capturedScrollTop: Number(anchor.scrollTop || 0),
      phaseBefore,
      phaseAfter: Number(this._scrollAnchorVisualPhase || 0),
      sectionTop: this.sectionByRenderedKey?.get(sectionOccurrenceKey)?.top ?? null,
      caller: diagnosticCallers(),
    });
  }

  restoreScrollAnchorPosition(anchor) {
    if (!this.scrollEl || !anchor) return;
    // A gallery hidden behind a phone page has no box: it reports zero offsets and ignores scrollTop writes, so
    // aligning there would book the anchor's whole offset as a lasting visual phase (restored 647 instead of 700).
    const layoutRect = this.scrollEl.getBoundingClientRect?.();
    if (layoutRect && layoutRect.width === 0 && layoutRect.height === 0) return;
    this.scrollEl.scrollLeft = Number(anchor.scrollLeft || 0);
    // At the root, hydration must preserve the top rather than follow a preview card.
    if (Number(anchor.scrollTop || 0) <= 0) {
      this.applyScrollAnchorVisualPhase(0);
      this.scrollEl.scrollTop = 0;
      return;
    }
    const albumKey = String(anchor.albumKey || '');
    if (albumKey) {
      const sectionOccurrenceKey = String(anchor.sectionOccurrenceKey || '');
      const albumTriggers = Array.from(
        this.containerEl.querySelectorAll('[data-open-tracklist="1"][data-album-key]'),
      );
      const matchesCapturedTrigger = (element) => !anchor.triggerKind
        || (element.matches?.('.album-card__artbox-trigger') ? 'artbox' : 'title') === anchor.triggerKind;
      const matchingAlbumTriggers = albumTriggers.filter((element) => (
        String(element.getAttribute('data-album-key') || '') === albumKey
        && matchesCapturedTrigger(element)
      ));
      const anchorAlbumName = String(anchor.albumName || '');
      const anchorAlbumYear = String(anchor.albumYear ?? '');
      const matchesCapturedRelease = (element) => {
        if (!anchorAlbumName) return true;
        try {
          const album = JSON.parse(element.getAttribute('data-album') || '{}');
          return String(album?.name || '') === anchorAlbumName
            && (!anchorAlbumYear || String(album?.year ?? '') === anchorAlbumYear);
        } catch (_error) {
          return false;
        }
      };
      const anchorCardTrigger = (
        sectionOccurrenceKey
          ? matchingAlbumTriggers.find((element) => (
            this.getRenderedSectionOccurrenceKey(element, this.containerEl) === sectionOccurrenceKey
            && matchesCapturedRelease(element)
          ))
          : null
      );
      const capturedOccurrenceStillExists = this.sectionByRenderedKey.has(sectionOccurrenceKey);
      const fallbackAlbumTrigger = !sectionOccurrenceKey || !capturedOccurrenceStillExists
        ? matchingAlbumTriggers[0] || null
        : null;
      const renamedKeyTrigger = !anchorCardTrigger && anchorAlbumName
        ? albumTriggers.find((element) => {
          if (!matchesCapturedTrigger(element)) return false;
          if (this.getRenderedSectionOccurrenceKey(element, this.containerEl) !== sectionOccurrenceKey) {
            return false;
          }
          return matchesCapturedRelease(element);
        }) || null
        : null;
      const resolvedAnchorCardTrigger = anchorCardTrigger || renamedKeyTrigger || fallbackAlbumTrigger;
      if (resolvedAnchorCardTrigger instanceof HTMLElement && typeof this.scrollEl.getBoundingClientRect === 'function') {
        const scrollRect = this.scrollEl.getBoundingClientRect();
        const anchorElement = anchor.anchorBox === 'row'
          ? resolvedAnchorCardTrigger.closest?.('.album-row') || resolvedAnchorCardTrigger
          : anchor.anchorBox === 'card'
            ? resolvedAnchorCardTrigger.closest?.('.album-card') || resolvedAnchorCardTrigger
            : resolvedAnchorCardTrigger;
        const anchorRect = anchorElement.getBoundingClientRect();
        const delta = (anchorRect.top + Number(anchor.artworkFraction || 0) * Number(anchorRect.height || 0) - scrollRect.top) - Number(anchor.offsetTop || 0);
        this.applyAnchoredScrollTop(Number(this.scrollEl.scrollTop || 0) + delta);
        return;
      }
      if (sectionOccurrenceKey && anchorAlbumName) {
        const occurrenceSection = this.sectionByRenderedKey.get(sectionOccurrenceKey);
        const modeledSection = occurrenceSection?.kind === 'artist' ? occurrenceSection : undefined;
        const modeledBlocks = Array.isArray(modeledSection?.blocksData)
          ? modeledSection.blocksData
          : modeledSection ? this.getBlocksForSection(modeledSection) : [];
        const findModeledBlockIndex = (matchesAlbum) => modeledBlocks.findIndex((block) => (
          block?.kind === 'row'
          && Array.isArray(block.albums)
          && block.albums.some(matchesAlbum)
        ));
        const matchesCapturedModeledRelease = (album) => (
          String(album?.name || '') === anchorAlbumName
          && (!anchorAlbumYear || String(album?.year ?? '') === anchorAlbumYear)
        );
        let blockIndex = findModeledBlockIndex((album) => (
          getAlbumRequestKey(album) === albumKey || getAlbumIdentity(album) === albumKey
        ));
        if (blockIndex < 0) {
          blockIndex = findModeledBlockIndex(matchesCapturedModeledRelease);
        }
        if (blockIndex >= 0) {
          const modeledBlockOffset = Number(modeledSection.blockOffsets?.[blockIndex]);
          const modeledSectionTop = Number(modeledSection.top);
          if (Number.isFinite(modeledBlockOffset) && Number.isFinite(modeledSectionTop)) {
            const modeledCardTop = modeledSectionTop + this.sectionHeaderHeight + modeledBlockOffset;
            this.applyAnchoredScrollTop(
              Math.max(0, modeledCardTop + Number(anchor.artworkInset || 0)
                + Number(anchor.artworkFraction || 0) * (this.cardTrackWidth - Number(anchor.artworkTrim || 0)) - Number(anchor.offsetTop || 0)),
            );
            return;
          }
        }
      }
    }
    const sectionKey = String(anchor.sectionKey || '');
    const blockIndex = String(anchor.blockIndex || '');
    if (!sectionKey || !blockIndex) {
      this.scrollEl.scrollTop = Number(anchor.scrollTop || 0);
      return;
    }
    const anchorRow = Array.from(this.containerEl.querySelectorAll('.album-row[data-section-key][data-block-index]')).find((rowEl) => (
      String(rowEl.getAttribute('data-section-key') || '') === sectionKey
      && String(rowEl.getAttribute('data-block-index') || '') === blockIndex
    ));
    if (!(anchorRow instanceof HTMLElement) || typeof this.scrollEl.getBoundingClientRect !== 'function') {
      this.scrollEl.scrollTop = Number(anchor.scrollTop || 0);
      return;
    }
    const scrollRect = this.scrollEl.getBoundingClientRect();
    const anchorRect = anchorRow.getBoundingClientRect();
    const delta = (anchorRect.top - scrollRect.top) - Number(anchor.offsetTop || 0);
    this.applyAnchoredScrollTop(Number(this.scrollEl.scrollTop || 0) + delta);
  }

  restoreOwnedScrollAnchor(anchor) {
    this.restoreScrollAnchor(anchor);
    this._pendingStabilizationScroll = {
      generation: this._stabilizeGeneration,
      scrollLeft: Number(this.scrollEl?.scrollLeft || 0),
      scrollTop: Number(this.scrollEl?.scrollTop || 0),
    };
  }

  scrollToArtist(artist) {
    const normalizedArtist = String(artist || '').trim();
    if (!normalizedArtist) return false;
    const section = this.artistSectionByName.get(normalizedArtist);
    if (!section) return false;
    if (this._scrollRestoreRaf) {
      cancelBrowserAnimationFrame(this._scrollRestoreRaf);
      this._scrollRestoreRaf = null;
    }
    this._absoluteScrollRestore = null;
    this.invalidateScrollStabilization();
    this._resetScrollAfterMeasure = false;
    this.applyScrollAnchorVisualPhase(0);
    this.applyAnchoredScrollTop(Math.max(
      0,
      Number(section.top || 0) + Number(this.sectionHeaderHeight || 0),
    ));
    this.lastKey = '';
    this.render(true);
    const renderedHeader = Array.from(this.containerEl.querySelectorAll('[data-scroll-artist]')).find((candidate) => (
      String(candidate.getAttribute('data-scroll-artist') || '') === normalizedArtist
    ));
    const renderedRows = renderedHeader instanceof HTMLElement
      ? renderedHeader.parentElement?.querySelector?.('.artist-rows')
      : null;
    if (renderedRows instanceof HTMLElement) {
      const scrollRect = this.scrollEl.getBoundingClientRect();
      const scrollContentTop = scrollRect.top + Number(this.scrollEl.clientTop || 0);
      const renderedDelta = renderedRows.getBoundingClientRect().top - scrollContentTop;
      if (Math.abs(renderedDelta) >= (1 / 64)) {
        this.applyAnchoredScrollTop(Number(this.scrollEl.scrollTop || 0) + renderedDelta);
      }
    }
    return true;
  }

  invalidateScrollStabilization(options = {}) {
    this._stabilizeGeneration += 1;
    this._pendingStabilizationScroll = null;
    if (this._stabilizeRaf) {
      cancelBrowserAnimationFrame(this._stabilizeRaf);
      this._stabilizeRaf = null;
    }
    if (options.cancelScrollRestore === true) {
      this._absoluteScrollRestore = null;
      if (this._scrollRestoreRaf) {
        cancelBrowserAnimationFrame(this._scrollRestoreRaf);
        this._scrollRestoreRaf = null;
      }
      return;
    }
    if (options.preserveAbsoluteScroll === true || !this._absoluteScrollRestore) return;
    this._absoluteScrollRestore = null;
    if (!this._scrollRestoreRaf) return;
    cancelBrowserAnimationFrame(this._scrollRestoreRaf);
    this._scrollRestoreRaf = null;
  }

  isPendingStabilizationScroll() {
    const pending = this._pendingStabilizationScroll;
    return Boolean(
      pending
      && pending.generation === this._stabilizeGeneration
      && pending.scrollTop === Number(this.scrollEl?.scrollTop || 0)
      && pending.scrollLeft === Number(this.scrollEl?.scrollLeft || 0)
    );
  }

  restoreOwnedAbsoluteScrollPosition(position) {
    if (
      !this.scrollEl
      || !Number.isFinite(Number(position?.scrollTop))
      || !Number.isFinite(Number(position?.scrollLeft))
    ) return false;
    this.invalidateScrollStabilization();
    // Returning from a mobile child page supersedes any deferred reset that
    // belonged to the artist selection which produced the retained parent.
    this._resetScrollAfterMeasure = false;
    const preservedAbsoluteScroll = {
      renderGeneration: this._renderGeneration,
      scrollLeft: Math.max(0, Number(position.scrollLeft)),
      scrollTop: Math.max(0, Number(position.scrollTop)),
    };
    this._absoluteScrollRestore = preservedAbsoluteScroll;
    const restoreScroll = () => {
      if (this._absoluteScrollRestore !== preservedAbsoluteScroll) return;
      this.scrollEl.scrollLeft = preservedAbsoluteScroll.scrollLeft;
      this.scrollEl.scrollTop = preservedAbsoluteScroll.scrollTop;
      this._pendingStabilizationScroll = {
        generation: this._stabilizeGeneration,
        scrollLeft: preservedAbsoluteScroll.scrollLeft,
        scrollTop: preservedAbsoluteScroll.scrollTop,
      };
      this.primeVisibleCoverImages();
    };
    restoreScroll();
    this._scrollRestoreRaf = scheduleBrowserAnimationFrame(() => {
      this._scrollRestoreRaf = null;
      restoreScroll();
    });
    return true;
  }

  setGroups(primaryGroups, familyGroups, fallbackGroups = null, options = {}, layoutConfig = null) {
    if (this._pinchPreview) {
      if (options.preserveMountedGalleryChildren && options.preserveScroll
        && !options.resetScrollForUserArtistSelection
        && this._pinchPreview.mode === (state?.gallery?.mainState?.view || state?.view?.gallery_display_mode)) {
        this._deferredSetGroups = { primaryGroups, familyGroups, fallbackGroups, options, layoutConfig };
        return;
      }
      if (typeof cancelMobileGalleryPinch === 'function') cancelMobileGalleryPinch();
      this.finishPinchPreview(this.columns, { cancelled: true });
    }
    // The regrouped state already holds every queued continuation page.
    this._deferredAppends = [];
    const shouldDeferMountedGroupUpdate = (
      Boolean(options.preserveScroll)
      && options.preserveMountedGalleryChildren === true
      && options.resetScrollForUserArtistSelection !== true
      && options.preserveAbsoluteScroll !== true
      && !this._absoluteScrollRestore
      && (
        this._touchScrollGestureActive
        || !this.isScrollSettled
        || !this.hasMeasurableScrollSurface()
      )
    );
    if (shouldDeferMountedGroupUpdate) {
      this._deferredSetGroups = {
        primaryGroups,
        familyGroups,
        fallbackGroups,
        options,
        layoutConfig,
      };
      this.recordDiagnosticEvent('group-update-deferred', {
        touchGestureActive: this._touchScrollGestureActive,
      });
      return;
    }
    this._deferredSetGroups = null;
    this._deferredArtistTreeSettlement = false;
    this._artistTreeReflowAnchor = undefined;
    this._deferredResizeOptions = null;
    const supersededScrollRenderRafOwner = Number(this._raf || 0);
    const ownedAbsoluteScrollPosition = (
      options.preserveAbsoluteScroll !== false
      && this._absoluteScrollRestore?.renderGeneration === this._renderGeneration
    )
      ? {
        scrollLeft: this._absoluteScrollRestore.scrollLeft,
        scrollTop: this._absoluteScrollRestore.scrollTop,
      }
      : null;
    this._renderGeneration += 1;
    const renderGeneration = this._renderGeneration;
    this._preserveExistingChildrenGeneration = options.preserveMountedGalleryChildren
      ? renderGeneration
      : -1;
    if (typeof galleryCoverLoadScheduler !== 'undefined') {
      if (
        String(state?.view?.selected_artist || '').trim()
        && typeof galleryCoverLoadScheduler.ensureFamilyPrefetchReconciliation === 'function'
      ) {
        galleryCoverLoadScheduler.ensureFamilyPrefetchReconciliation();
      }
      this._coverLoadGeneration = galleryCoverLoadScheduler.startGeneration();
    }
    if (this._raf) {
      cancelBrowserAnimationFrame(this._raf);
      this._raf = null;
    }
    // The settled restore below makes the page requests for this layout.
    this._scrollPageRequestPending = false;
    if (this._scrollRenderFallbackTimer) {
      clearBrowserTimeout(this._scrollRenderFallbackTimer);
      this._scrollRenderFallbackTimer = 0;
    }
    if (this._measureRaf) {
      cancelBrowserAnimationFrame(this._measureRaf);
      this._measureRaf = null;
    }
    if (this._scrollRestoreRaf) {
      cancelBrowserAnimationFrame(this._scrollRestoreRaf);
      this._scrollRestoreRaf = null;
    }
    this.cancelScrollResetAtFirstLayout();
    this.invalidateScrollStabilization();
    if (this._measureTimeout) {
      clearBrowserTimeout(this._measureTimeout);
      this._measureTimeout = 0;
    }
    this.isScrollSettled = true;
    this.setLayoutConfig(layoutConfig);
    const preserveScroll = Boolean(options.preserveScroll)
      && options.resetScrollForUserArtistSelection !== true;
    this._resetScrollAfterMeasure = !preserveScroll;
    this.bufferSectionsOverride = !preserveScroll && Boolean(state.view?.selected_artist) ? 0 : null;
    const requestedAbsoluteScroll = options.absoluteScrollPosition
      && Number.isFinite(Number(options.absoluteScrollPosition.scrollTop))
      && Number.isFinite(Number(options.absoluteScrollPosition.scrollLeft))
      ? {
        scrollLeft: Math.max(0, Number(options.absoluteScrollPosition.scrollLeft)),
        scrollTop: Math.max(0, Number(options.absoluteScrollPosition.scrollTop)),
      }
      : null;
    const preservedAbsoluteScroll = preserveScroll && (
      options.preserveAbsoluteScroll === true
      || ownedAbsoluteScrollPosition
    )
      ? {
        renderGeneration,
        scrollLeft: requestedAbsoluteScroll?.scrollLeft
          ?? ownedAbsoluteScrollPosition?.scrollLeft
          ?? Number(this.scrollEl?.scrollLeft || 0),
        scrollTop: requestedAbsoluteScroll?.scrollTop
          ?? ownedAbsoluteScrollPosition?.scrollTop
          ?? Number(this.scrollEl?.scrollTop || 0),
      }
      : null;
    const semanticScrollAnchorIsCurrent = options.semanticScrollAnchor && (
      !Number.isSafeInteger(options.semanticScrollOwnerGeneration)
      || options.semanticScrollOwnerGeneration === this._userScrollIntentGeneration
    );
    const preservedAnchor = preserveScroll && !preservedAbsoluteScroll
      ? (semanticScrollAnchorIsCurrent ? options.semanticScrollAnchor : this.captureScrollAnchor())
      : null;
    this._absoluteScrollRestore = preservedAbsoluteScroll;
    // A render that goes to a place of its own leaves the one the gallery rested at.
    if (!preservedAnchor || (semanticScrollAnchorIsCurrent && preservedAnchor.albumKey !== this._restingPlace?.albumKey)) {
      this._restingPlace = null;
    }
    this._pinchSettlementAnchor = Number.isFinite(preservedAnchor?.artworkFraction) ? preservedAnchor : null;
    // Only a root gallery with earlier or later pages still to load can hold
    // empty space above or below its sections.
    const pagedRootRender = preserveScroll
      && typeof isPagedRootGallery === 'function' && isPagedRootGallery(state.view);
    const rootHasEarlierPages = pagedRootRender && Boolean(state.view.gallery_page?.has_previous);
    const previousLeadingExtent = rootHasEarlierPages ? this._leadingExtent : 0;
    const previousSectionByKey = this.sectionByKey;
    this._leadingExtent = 0;
    // A window refresh can end above the previous content's end; the gallery
    // keeps that end reachable, so a restored scroll position is not clamped,
    // until later pages load in its place.
    if (!pagedRootRender || !state.view.gallery_page?.has_more) this._heldContentBottom = 0;
    else if (options.holdGalleryScrollTop === true) {
      this._heldContentBottom = Math.max(this._heldContentBottom, Number(this.totalHeight || 0));
    }
    const sections = [];
    const renderedPrimaryGroups = buildDisplayGroups(primaryGroups);
    const renderedFamilyGroups = buildDisplayGroups(familyGroups);
    const renderedFallbackGroups = buildDisplayGroups(fallbackGroups || state.view.artist_groups || []);
    const selectedFamilyCoverOwner = String(state?.view?.selected_artist || '').trim();
    const renderedArtistGroupCount = renderedPrimaryGroups.length || renderedFamilyGroups.length
      ? renderedPrimaryGroups.length + renderedFamilyGroups.length
      : renderedFallbackGroups.length;
    this.showArtistSectionHeaders = typeof options.showArtistSectionHeaders === 'boolean'
      ? options.showArtistSectionHeaders
      : (!selectedFamilyCoverOwner || renderedArtistGroupCount > 1);
    if (selectedFamilyCoverOwner) {
      const selectedFamilyFilterActive = Boolean(state?.view?.primary_filter_active)
        || (Array.isArray(state?.view?.related_filter_artists)
          && state.view.related_filter_artists.length > 0);
      if (
        selectedFamilyCoverOwner !== this._selectedFamilyCoverOwner
        || !selectedFamilyFilterActive
      ) {
        this._selectedFamilyCoverUrls.clear();
        this._selectedFamilyCoverOwner = selectedFamilyCoverOwner;
      }
      [...renderedPrimaryGroups, ...renderedFamilyGroups].forEach((group) => {
        (Array.isArray(group?.albums) ? group.albums : []).forEach((album) => {
          const productionUrl = buildAlbumDisplayCoverUrl(album);
          if (productionUrl) this._selectedFamilyCoverUrls.add(productionUrl);
        });
      });
    } else {
      this._selectedFamilyCoverUrls.clear();
      this._selectedFamilyCoverOwner = '';
    }
    if (renderedPrimaryGroups.length) renderedPrimaryGroups.forEach((group) => sections.push({ kind: 'artist', group, sectionType: 'primary', sectionKey: '' }));
    if (renderedFamilyGroups.length) {
      sections.push({ kind: 'label', title: 'Family', albumCount: renderedFamilyGroups.reduce((total, group) => total + group.albums.length, 0) });
      renderedFamilyGroups.forEach((group) => sections.push({ kind: 'artist', group, sectionType: 'family', sectionKey: '' }));
    }
    if (!renderedPrimaryGroups.length && !renderedFamilyGroups.length) {
      renderedFallbackGroups.forEach((group) => sections.push({ kind: 'artist', group, sectionType: 'all', sectionKey: '' }));
    }
    const previousSectionsByMeasurementKey = new Map(
      this.sections
        .filter((section) => section.kind === 'artist' && section.measurementKey)
        .map((section) => [section.measurementKey, section]),
    );
    this._sectionOccurrences = new Map();
    sections.forEach((section) => {
      if (section.kind === 'artist') this.keyArtistSection(section, previousSectionsByMeasurementKey);
    });
    this.sections = sections;
    rebuildAlbumIndex(
      sections
        .filter((section) => section.kind === 'artist')
        .map((section) => section.group),
    );
    this.lastKey = '';
    this.recalculate();
    if (rootHasEarlierPages) {
      this.setLeadingExtent(this.resolveLeadingExtent(
        previousSectionByKey,
        previousLeadingExtent,
        options.holdGalleryScrollTop === true,
      ));
    }
    if (!preserveScroll && this.scrollEl) {
      this.applyScrollAnchorVisualPhase(0);
      this.scrollEl.scrollTop = 0;
      // A scroller without a layout box ignores that, and its first laid-out frame would paint the previous
      // artist's place (FTC-ALBUM-DETAILS-021): the reset waits for that frame's layout, before it paints.
      if (!this.hasMeasurableScrollSurface()) this.resetScrollAtFirstLayout();
    }
    if (preservedAbsoluteScroll && this.scrollEl) {
      this.scrollEl.scrollLeft = preservedAbsoluteScroll.scrollLeft;
      this.scrollEl.scrollTop = preservedAbsoluteScroll.scrollTop;
    }
    const previousActiveRenderRafOwner = this._activeRenderRafOwner;
    if (supersededScrollRenderRafOwner) {
      this._activeRenderRafOwner = supersededScrollRenderRafOwner;
      this.updateScrollDiagnostic(supersededScrollRenderRafOwner, true);
    }
    try {
      this.render(true, {
        preserveExistingChildren: Boolean(options.preserveMountedGalleryChildren),
      });
    } finally {
      this._activeRenderRafOwner = previousActiveRenderRafOwner;
    }
    const scheduleSettledScrollRestore = (restoreScroll) => {
      let scrollRestoreRafOwner = 0;
      scrollRestoreRafOwner = scheduleBrowserAnimationFrame(() => {
        if (
          this._scrollRestoreRaf !== scrollRestoreRafOwner
          || renderGeneration !== this._renderGeneration
        ) return;
        this._scrollRestoreRaf = null;
        restoreScroll();
        if (typeof loadPreviousRootGalleryPage === 'function') void loadPreviousRootGalleryPage();
        if (typeof loadNextRootGalleryPage === 'function') void loadNextRootGalleryPage();
        if (this._raf) return;
        const latestRender = this.diagnostics.latestRender;
        if (
          Number(latestRender?.renderGeneration || 0) !== renderGeneration
          || Math.abs(
            Number(latestRender?.viewportTop || 0) - Number(this.scrollEl?.scrollTop || 0),
          ) > 2
        ) return;
        this.updateScrollDiagnostic(scrollRestoreRafOwner);
        this.diagnostics.latestRender = {
          ...latestRender,
          renderRafOwner: scrollRestoreRafOwner,
        };
        this.recordDiagnosticEvent('scroll-restore-settled', {
          renderGeneration,
          renderRafOwner: scrollRestoreRafOwner,
          scrollTop: Number(this.scrollEl?.scrollTop || 0),
        });
      });
      this._scrollRestoreRaf = scrollRestoreRafOwner;
    };
    if (!preserveScroll && this.scrollEl) {
      const resetScroll = () => {
        if (renderGeneration !== this._renderGeneration) return;
        this.applyScrollAnchorVisualPhase(0);
        this.scrollEl.scrollTop = 0;
        this.primeVisibleCoverImages();
      };
      resetScroll();
      scheduleSettledScrollRestore(resetScroll);
    } else if (preserveScroll && this.scrollEl) {
      const restoreScroll = () => {
        if (renderGeneration !== this._renderGeneration) return;
        if (preservedAbsoluteScroll) {
          if (this._absoluteScrollRestore !== preservedAbsoluteScroll) return;
          this.scrollEl.scrollLeft = preservedAbsoluteScroll.scrollLeft;
          this.scrollEl.scrollTop = preservedAbsoluteScroll.scrollTop;
          this._pendingStabilizationScroll = {
            generation: this._stabilizeGeneration,
            scrollLeft: preservedAbsoluteScroll.scrollLeft,
            scrollTop: preservedAbsoluteScroll.scrollTop,
          };
        } else {
          const previousScrollTop = Number(this.scrollEl.scrollTop || 0);
          this.restoreScrollAnchor(preservedAnchor);
          if (preservedAnchor?.albumKey && Math.abs(Number(this.scrollEl.scrollTop || 0) - previousScrollTop) > 1) {
            this.render(true);
            this.restoreScrollAnchor(preservedAnchor);
          }
          this._pendingStabilizationScroll = {
            generation: this._stabilizeGeneration,
            scrollLeft: Number(this.scrollEl.scrollLeft || 0),
            scrollTop: Number(this.scrollEl.scrollTop || 0),
          };
        }
        this.primeVisibleCoverImages();
      };
      restoreScroll();
      scheduleSettledScrollRestore(restoreScroll);
    }
  }

  // Keys an artist section by type, artist and occurrence, carrying over the
  // row measurements of the section it replaces.
  keyArtistSection(section, previousSectionsByMeasurementKey) {
    const artistKey = artistSectionGroupKey(section.group);
    const measurementArtistKey = `${section.sectionType}\u0000${artistKey}`;
    const occurrence = Number(this._sectionOccurrences.get(measurementArtistKey) || 0);
    this._sectionOccurrences.set(measurementArtistKey, occurrence + 1);
    section.measurementKey = `${measurementArtistKey}\u0000${occurrence}`;
    section.sectionKey = `${section.sectionType}:${artistKey}:${occurrence}`;
    const previousSection = previousSectionsByMeasurementKey.get(section.measurementKey);
    if (!previousSection) return;
    section.rowGeometryKey = previousSection.rowGeometryKey;
    section.blockHeights = Array.isArray(previousSection.blockHeights) ? previousSection.blockHeights.slice() : [];
    section.blockMeasureKeys = Array.isArray(previousSection.blockMeasureKeys) ? previousSection.blockMeasureKeys.slice() : [];
    section.measuredBlockKeys = Array.isArray(previousSection.measuredBlockKeys) ? previousSection.measuredBlockKeys.slice() : [];
    section.carriedBlockKeys = Array.isArray(previousSection.carriedBlockKeys) ? previousSection.carriedBlockKeys.slice() : [];
  }

  // A root gallery continuation replaces the trailing sections showing
  // `replacedGroups` (an artist split across the page boundary) and appends
  // `groups`. Only those sections are keyed, laid out and indexed; earlier
  // sections keep their geometry, measurements and mounted DOM. Returns false,
  // changing nothing, when the mounted sections cannot take the append, so the
  // caller regroups instead. During touch or unsettled scroll input the append
  // is queued, like a mounted setGroups update, and replays once input settles;
  // `regroup` then runs if the replay is refused.
  appendGroups(groups, replacedGroups = [], regroup = null) {
    if (
      !this._deferredSetGroups && !this._absoluteScrollRestore
      && (this._deferredAppends.length || this._touchScrollGestureActive || !this.isScrollSettled)
    ) {
      this._deferredAppends.push({ groups, replacedGroups, regroup });
      this.recordDiagnosticEvent('group-update-deferred', {
        touchGestureActive: this._touchScrollGestureActive,
      });
      return true;
    }
    return this.appendGroupsNow(groups, replacedGroups);
  }

  // Replays queued appends as one new render generation. A refused replay
  // regroups from the loaded state, which already includes the later pages.
  replayDeferredAppends(deferredAppends) {
    this._renderGeneration += 1;
    this._preserveExistingChildrenGeneration = this._renderGeneration;
    // The replay completes the scroll that deferred it, as a setGroups render does.
    const scrollRenderOwner = Number(this.diagnostics.latestScroll?.renderRafOwner || 0);
    if (scrollRenderOwner) this.updateScrollDiagnostic(scrollRenderOwner, true);
    for (const { groups, replacedGroups, regroup } of deferredAppends) {
      if (this.appendGroupsNow(groups, replacedGroups)) continue;
      regroup?.();
      return;
    }
  }

  appendGroupsNow(groups, replacedGroups) {
    const sections = this._sections;
    const firstReplaced = sections.length - replacedGroups.length;
    const last = sections[sections.length - 1];
    if (
      this._deferredSetGroups || !this._rowLayout || firstReplaced < 0
      || !this.hasMeasurableScrollSurface()
      || (last && (last.kind !== 'artist' || last.sectionType !== 'all'))
      || replacedGroups.some((group, offset) => (
        artistSectionGroupKey(sections[firstReplaced + offset].group) !== artistSectionGroupKey(group)
      ))
    ) return false;
    // Only a replaced section can move mounted content; earlier sections keep their place.
    const anchor = replacedGroups.length ? this.captureScrollAnchor() : null;
    const replaced = sections.splice(firstReplaced);
    const replacedByMeasurementKey = new Map();
    for (const section of replaced) {
      replacedByMeasurementKey.set(section.measurementKey, section);
      const measurementArtistKey = section.measurementKey.slice(0, section.measurementKey.lastIndexOf('\u0000'));
      this._sectionOccurrences.set(measurementArtistKey, this._sectionOccurrences.get(measurementArtistKey) - 1);
      this.sectionByRenderedKey.delete(this.getRenderedSectionKey(section));
      this.sectionByKey.delete(section.sectionKey);
      const artist = String(section.group?.artist || '');
      if (this.artistSectionByName.get(artist) === section) this.artistSectionByName.delete(artist);
      this.totalHeight -= section.height;
    }
    // Drop the replaced sections' recorded shifts: their replacements are laid
    // out afresh and must not move the sections appended after them.
    this._sectionShifts.resize(firstReplaced);
    this._sectionShifts.resize(firstReplaced + groups.length);
    // Appended sections are unshifted, so every one stores its true top less
    // the shifts recorded before it.
    let layoutTop = this.totalHeight - this._sectionShifts.offset - this._sectionShifts.before(firstReplaced);
    groups.forEach((group, offset) => {
      const section = { kind: 'artist', group, sectionType: 'all', sectionKey: '' };
      this.keyArtistSection(section, replacedByMeasurementKey);
      this.layoutArtistSection(section, this._rowLayout);
      this.placeSection(section, firstReplaced + offset, layoutTop);
      layoutTop += section.height;
      this.totalHeight += section.height;
      sections.push(section);
      this.sectionByRenderedKey.set(this.getRenderedSectionKey(section), section);
      const artist = String(group?.artist || '');
      if (!this.artistSectionByName.has(artist)) this.artistSectionByName.set(artist, section);
    });
    state.gallery.albumIndex ??= new Map();
    indexGalleryAlbums(groups, state.gallery.albumIndex);
    this.render(false, { preserveExistingChildren: true });
    if (anchor?.albumKey || anchor?.sectionKey) this.restoreOwnedScrollAnchor(anchor);
    return true;
  }

  getBlocksForSection(section, columns = this.columns) {
        const albums = Array.isArray(section.group?.albums) ? section.group.albums : [];
        const uniqueAlbums = [];
        const albumIndexByIdentity = new Map();
        albums.forEach((album) => {
            const identity = getAlbumIdentity(album);
            if (!identity) {
                uniqueAlbums.push(album);
                return;
            }
            const existingIndex = albumIndexByIdentity.get(identity);
            if (existingIndex === undefined) {
                albumIndexByIdentity.set(identity, uniqueAlbums.length);
                uniqueAlbums.push(album);
                return;
            }
            const existingAlbum = uniqueAlbums[existingIndex];
            if (
                existingAlbum?.artist_relationship === 'featured'
                && album?.artist_relationship !== 'featured'
            ) {
                uniqueAlbums[existingIndex] = album;
            }
        });
        // A split release belongs to each of its equally main artists, never under Featured On.
        const isFeaturedOnly = (album) => album?.artist_relationship === 'featured'
          && !(typeof isGallerySplitAlbum === 'function' && isGallerySplitAlbum(album));
        const sectioned = showsGalleryAlbumSections(state?.view);
        const orderedAlbums = sectioned ? galleryAlbumsByShownYear(uniqueAlbums) : uniqueAlbums;
        const ownedAlbums = orderedAlbums.filter((album) => !isFeaturedOnly(album));
        const featuredAlbums = orderedAlbums.filter(isFeaturedOnly);
        // Separate: split albums leave the artist's own rows for one section per release type.
        const splitAlbums = state?.gallery?.mainState?.splitAlbums === 'separate'
          ? ownedAlbums.filter((album) => isGallerySplitAlbum(album)) : [];
        const artistAlbums = splitAlbums.length ? ownedAlbums.filter((album) => !splitAlbums.includes(album)) : ownedAlbums;
    const blocks = [];
        let headings = 0;
        const appendHeading = (title, count, extra = {}) => {
            blocks.push({ kind: 'subheading', title, count, heading: headings, ...extra });
            headings += 1;
        };
        const appendRows = (rowAlbums) => {
            for (let start = 0; start < rowAlbums.length; start += columns) {
                blocks.push({ kind: 'row', albums: rowAlbums.slice(start, start + columns) });
            }
        };
        // An artist's page, and any artist with split sections, lists the artist's own releases by section.
        const albumSections = sectioned || splitAlbums.length
          ? groupGalleryAlbumsBySection(artistAlbums, sectioned ? galleryArtistSections(state.view) : null) : [];
        if (splitAlbums.length || albumSections.length > 1 || albumSections[0]?.subsections.length) {
            albumSections.forEach(({ title, albums: ownAlbums, subsections }) => {
                appendHeading(title, subsections.reduce((total, subsection) => total + subsection.albums.length, ownAlbums.length));
                appendRows(ownAlbums);
                subsections.forEach((subsection) => {
                    appendHeading(subsection.title, subsection.albums.length, { nested: true });
                    appendRows(subsection.albums);
                });
            });
        } else {
            appendRows(artistAlbums);
        }
        // A split with a type of its own (a live split) is under that type; every other one is under one heading.
        const plainSplitTypes = ['', 'split', 'unknown'];
        GALLERY_ALBUM_TYPES.forEach(({ key, label }) => {
            const typedSplits = plainSplitTypes.includes(key) ? [] : splitAlbums.filter((album) => galleryAlbumType(album) === key);
            if (!typedSplits.length) return;
            appendHeading(`${label} Split`, typedSplits.length);
            appendRows(typedSplits);
        });
        const plainSplits = splitAlbums.filter((album) => plainSplitTypes.includes(galleryAlbumType(album)));
        if (plainSplits.length) {
            appendHeading('Split Albums', plainSplits.length);
            appendRows(plainSplits);
        }
        if (featuredAlbums.length) {
            appendHeading('Featured On', featuredAlbums.length);
            appendRows(featuredAlbums);
        }
    return blocks.length ? blocks : [];
  }

  getBlockMeasureKey(block) {
    if (!block || block.kind !== 'row') {
      return `static:${block?.kind || 'unknown'}:${block?.title || ''}`;
    }
    // What decides whether the row has a genre line (fitGalleryCardGenres): genres that arrive later, or a rating given
    // on a phone, whose label shares the genres' line, measure it again.
    const genreKey = (album = {}) => {
      const genres = album.musicbrainz_genres;
      return Array.isArray(genres) && genres.length ? `~${genres[0]}+${genres.length - 1}*${getAlbumCardRating(album) || ''}` : '';
    };
    const albumKey = Array.isArray(block.albums)
      ? block.albums.map((album) => `${getAlbumIdentity(album)}${genreKey(album)}`).join('|')
      : '';
    return `row:${this.columns}:${albumKey}`;
  }

  // Resize observations arrive after layout and before paint: the first one with a box is the frame to reset in.
  resetScrollAtFirstLayout() {
    this.cancelScrollResetAtFirstLayout();
    if (typeof ResizeObserver !== 'function') return;
    const observer = new ResizeObserver(() => this.applyScrollResetAtFirstLayout());
    this._scrollResetAtFirstLayout = observer;
    observer.observe(this.scrollEl);
  }

  // Revealing the gallery resizes the grid before the gallery bar reads scrollTop, so the reset lands
  // there too: the bar names the selected artist from the first frame (FTC-ALBUM-DETAILS-021).
  applyScrollResetAtFirstLayout() {
    if (!this._scrollResetAtFirstLayout || !this.hasMeasurableScrollSurface()) return;
    this.cancelScrollResetAtFirstLayout();
    this.applyScrollAnchorVisualPhase(0);
    this.scrollEl.scrollTop = 0;
  }

  cancelScrollResetAtFirstLayout() {
    this._scrollResetAtFirstLayout?.disconnect();
    this._scrollResetAtFirstLayout = null;
  }

  hasMeasurableScrollSurface() {
    const rect = this.scrollEl?.getBoundingClientRect?.();
    if (!rect) return true;
    const width = Number(rect.width);
    const height = Number(rect.height);
    return !(
      Number.isFinite(width)
      && Number.isFinite(height)
      && (width <= 0 || height <= 0)
    );
  }

  get sections() {
    return this._sections;
  }

  // Lookups by rendered occurrence and by artist read one section instead of
  // scanning every loaded section.
  set sections(sections) {
    this._sections = sections;
    this.sectionByRenderedKey = new Map();
    this.artistSectionByName = new Map();
    sections.forEach((section) => {
      this.sectionByRenderedKey.set(this.getRenderedSectionKey(section), section);
      const artist = String(section.group?.artist || '');
      if (section.kind === 'artist' && !this.artistSectionByName.has(artist)) {
        this.artistSectionByName.set(artist, section);
      }
    });
  }

  get leadingExtent() {
    return this._leadingExtent;
  }

  get heldTrailingSpace() {
    return Math.max(0, this._heldContentBottom - Number(this.totalHeight || 0));
  }

  setLeadingExtent(extent) {
    this.totalHeight += extent - this._leadingExtent;
    this._leadingExtent = extent;
    this._sectionShifts.offset = extent;
    this.lastKey = '';
  }

  // A root window refresh that drops the loaded artists above it holds their
  // height as empty space while earlier pages remain to load, so the first
  // artist both layouts show keeps its previous top and every scroll position,
  // absolute or anchored, stays where it was. Only such a refresh (`mayGrow`)
  // widens the space; any other mounted render only narrows it, as earlier
  // pages arrive above the window.
  resolveLeadingExtent(previousSectionByKey, previousExtent, mayGrow) {
    for (const section of this.sections) {
      const previous = section.kind === 'artist' ? previousSectionByKey?.get(section.sectionKey) : null;
      if (!previous) continue;
      const extent = Math.max(0, Number(previous.top || 0) - Number(section.top || 0));
      return mayGrow ? extent : Math.min(previousExtent, extent);
    }
    return 0;
  }

  hasDeferredMountedGroupUpdate() {
    return Boolean(this._deferredSetGroups || this._deferredAppends.length);
  }

  // Columns and card track width the gallery takes at `width`. They depend only on the width, the selected card
  // size and the largest artist, never on the previous layout, so a fresh load, a window or DevTools resize and an
  // artist-tree fold all draw the same gallery at the same width. An artist-tree fold also models its final layout
  // with it, using the largest artist counted by the last full layout.
  resolveColumnGeometry(width) {
    const selectedCardWidth = resolveGalleryCardWidth(this.getLayoutConfig());
    const columnsFitting = cardWidth => Math.max(1, Math.floor((width + this.columnGap) / (cardWidth + this.columnGap)));
    const columns = columnsFitting(selectedCardWidth * MIN_GALLERY_CARD_WIDTH_RATIO);
    // When no artist fills a row, cards keep their selected size instead of stretching across empty space.
    if ((Number(this._largestArtistAlbumCount) || 0) < columns) {
      return { columns: columnsFitting(selectedCardWidth), cardTrackWidth: Math.min(selectedCardWidth, width) };
    }
    return { columns, cardTrackWidth: Math.floor(((width - (columns - 1) * this.columnGap) / columns) * 1000) / 1000 };
  }

  recalculate(options = {}) {
    this._rowLayout = null;
    if (!this.hasMeasurableScrollSurface()) return false;
    this.sectionHeaderHeight = this.showArtistSectionHeaders ? 42 : 0;
    const width = Math.max(1, this.scrollEl.clientWidth - 4);
    this._largestArtistAlbumCount = this.sections.reduce((largest, section) => Math.max(
      largest,
      Array.isArray(section?.group?.albums) ? section.group.albums.length : 0,
    ), 0);
    if (!options.preserveColumnGeometry) {
      ({ columns: this.columns, cardTrackWidth: this.cardTrackWidth } = this.resolveColumnGeometry(width));
      this._layoutWidth = width;
    }
    const displayMode = resolveGalleryRendererMode(state?.gallery?.mainState?.view || state?.view?.gallery_display_mode);
    const mobileGeometry = window.AlbumHavenClientLayout?.resolveMobileGalleryGeometry({
      viewportWidth: window.innerWidth, availableWidth: width, mode: displayMode,
      columns: window.AlbumHavenDevicePreferences?.read('mobileGridColumns', 3), gap: this.columnGap,
    });
    if (mobileGeometry) {
      this.columns = mobileGeometry.columns;
      this.cardTrackWidth = mobileGeometry.cardTrackWidth;
    }
    const rowGeometryKey = `${displayMode}:${this.columns}:${this.cardTrackWidth}`;
    let measuredRowHeight;
    for (const section of this.sections) {
      if (section.rowGeometryKey !== rowGeometryKey) continue;
      measuredRowHeight = findMeasuredRowHeight(section.blockHeights || [], section.blockMeasureKeys, section.measuredBlockKeys);
      if (measuredRowHeight) break;
    }
    const estimatedRowHeight = mobileGeometry?.estimatedRowHeight
      || (displayMode === 'covers' ? this.cardTrackWidth : measuredRowHeight)
      || this.collapsedRowHeight;
    this._layoutRowEstimateFromMeasurement = !mobileGeometry?.estimatedRowHeight && displayMode !== 'covers';
    this._layoutRowEstimateMeasured = Boolean(measuredRowHeight);
    const rowLayout = { rowGeometryKey, mobileGeometry, displayMode, estimatedRowHeight };
    this._sectionShifts = new VirtualSectionShifts(this.sections.length);
    this._sectionShifts.offset = this._leadingExtent;
    let offsetTop = 0;
    this.sectionByKey = new Map();
    this.sections.forEach((section, index) => {
      if (section.kind === 'label') section.height = this.labelHeight;
      else this.layoutArtistSection(section, rowLayout);
      this.placeSection(section, index, offsetTop);
      offsetTop += section.height;
    });
    this.totalHeight = offsetTop + this._leadingExtent;
    this._rowLayout = rowLayout;
  }

  layoutArtistSection(section, { rowGeometryKey, mobileGeometry, displayMode, estimatedRowHeight }) {
    // Measurements only survive while the card geometry stays the same.
    // In particular, picture-only rows are square from their first render.
    if (section.rowGeometryKey !== rowGeometryKey) this.carryOrDropRowMeasurements(section, rowGeometryKey, displayMode);
    section.rowGeometryKey = rowGeometryKey;
    const blocks = this.getBlocksForSection(section);
    const previousMeasureKeys = Array.isArray(section.blockMeasureKeys) ? section.blockMeasureKeys : [];
    const previousMeasuredKeys = Array.isArray(section.measuredBlockKeys) ? section.measuredBlockKeys : [];
    const previousCarriedKeys = Array.isArray(section.carriedBlockKeys) ? section.carriedBlockKeys : [];
    const nextMeasureKeys = blocks.map((block) => this.getBlockMeasureKey(block));
    section.blocksData = blocks;
    const previousBlockHeights = Array.isArray(section.blockHeights)
      ? section.blockHeights
      : [];
    const sectionMeasuredRowHeight = findMeasuredRowHeight(previousBlockHeights, previousMeasureKeys, previousMeasuredKeys);
    const sectionEstimatedRowHeight = mobileGeometry?.estimatedRowHeight
      || (displayMode === 'covers' ? this.cardTrackWidth : sectionMeasuredRowHeight)
      || estimatedRowHeight;
    section.blockHeights = blocks.map((block, index) => {
      if (block.kind === 'subheading') return this.subsectionLabelHeight;
      const measureKey = nextMeasureKeys[index];
      const hasMeasuredHeight = previousMeasureKeys[index] === measureKey
        && (previousMeasuredKeys[index] === measureKey || previousCarriedKeys[index] === measureKey)
        && Number(previousBlockHeights[index]) > 0;
      return hasMeasuredHeight ? Number(previousBlockHeights[index]) : sectionEstimatedRowHeight;
    });
    section.blockMeasureKeys = nextMeasureKeys;
    section.measuredBlockKeys = nextMeasureKeys.map((key, index) => (
      previousMeasureKeys[index] === key ? String(previousMeasuredKeys[index] || '') : ''
    ));
    section.carriedBlockKeys = nextMeasureKeys.map((key, index) => (
      previousMeasureKeys[index] === key ? String(previousCarriedKeys[index] || '') : ''
    ));
    this.layoutSectionBlocks(section);
    this.sectionByKey.set(section.sectionKey, section);
  }

  // A width change that keeps the mode and the columns changes every card by the same width, and so every row by
  // that difference in its square artwork. The rows keep their measured heights moved by it, to be measured again
  // when drawn. Falling back to the estimate instead laid out every row above a deep gallery again, and a one-pixel
  // resize moved it 40 artists back (FTC-GALLERY-NAV-036). List rows, and other geometry changes, are measured anew.
  carryOrDropRowMeasurements(section, rowGeometryKey, displayMode) {
    const [previousMode, previousColumns, previousTrack] = String(section.rowGeometryKey || '').split(':');
    const [, columns, track] = String(rowGeometryKey).split(':');
    const heightChange = Number(track) - Number(previousTrack);
    if (displayMode === 'list' || previousMode !== displayMode || previousColumns !== columns
      || !Number.isFinite(heightChange) || !Array.isArray(section.blockHeights)) {
      section.blockHeights = [];
      section.blockMeasureKeys = [];
      section.measuredBlockKeys = [];
      section.carriedBlockKeys = [];
      return;
    }
    const measureKeys = Array.isArray(section.blockMeasureKeys) ? section.blockMeasureKeys : [];
    const known = (index) => {
      const key = String(measureKeys[index] || '');
      return key.startsWith('row:') && (section.measuredBlockKeys?.[index] === key || section.carriedBlockKeys?.[index] === key)
        ? key : '';
    };
    section.carriedBlockKeys = measureKeys.map((_key, index) => known(index));
    section.blockHeights = section.blockHeights.map((height, index) => (
      section.carriedBlockKeys[index] ? Number(height) + heightChange : height
    ));
    section.measuredBlockKeys = measureKeys.map((key, index) => (
      String(key || '').startsWith('row:') ? '' : String(section.measuredBlockKeys?.[index] || '')
    ));
  }

  layoutSectionBlocks(section) {
    let blockOffset = 0;
    const blockCount = section.blockHeights.length;
    section.blockOffsets = section.blockHeights.map((height, index) => {
      const top = blockOffset;
      blockOffset += height || 0;
      if (index < blockCount - 1) blockOffset += this.rowGap;
      return top;
    });
    section.blocksHeight = blockOffset;
    section.height = this.sectionHeaderHeight + section.blocksHeight + this.sectionMarginBottom;
  }

  placeSection(section, index, top) {
    section.layoutIndex = index;
    section.layoutTop = top;
    section.layoutShifts = this._sectionShifts;
    if (!Object.getOwnPropertyDescriptor(section, 'top')?.get) {
      Object.defineProperties(section, VIRTUAL_SECTION_GEOMETRY);
    }
  }

  // A row measurement relayouts only its own section: unmeasured rows take the
  // section's measured height, and later sections move by the height change.
  reflowMeasuredSection(section) {
    const measuredRowHeight = findMeasuredRowHeight(section.blockHeights, section.blockMeasureKeys, section.measuredBlockKeys);
    if (this._layoutRowEstimateFromMeasurement && measuredRowHeight) {
      section.blockHeights = section.blockHeights.map((height, index) => {
        const measureKey = String(section.blockMeasureKeys?.[index] || '');
        return measureKey.startsWith('row:') && section.measuredBlockKeys?.[index] !== measureKey
          && section.carriedBlockKeys?.[index] !== measureKey
          ? measuredRowHeight
          : height;
      });
    }
    this.reflowSectionBlocks(section);
  }

  reflowSectionBlocks(section) {
    const previousHeight = section.height;
    this.layoutSectionBlocks(section);
    const delta = section.height - previousHeight;
    if (!delta) return;
    this._sectionShifts.add(section.layoutIndex, delta);
    this.totalHeight += delta;
  }

  updateScrollDiagnostic(renderRafOwner, coalesced = false) {
    const current = this.diagnostics.latestScroll;
    // A scroll of more than a viewport between two scroll events is kept apart from the bounded list (FTC-GALLERY-NAV-036).
    const scrollTop = Number(this.scrollEl?.scrollTop || 0);
    if (current && Math.abs(scrollTop - Number(current.scrollTop || 0)) > Number(this.scrollEl?.clientHeight || 0)) {
      this.recordDiagnosticEvent('scroll-jump', { from: Number(current.scrollTop || 0) });
    }
    const shouldReuseCurrent = coalesced
      && current
      && Number(current.renderRafOwner || 0) === Number(renderRafOwner || 0);
    const event = shouldReuseCurrent
      ? current
      : this.recordDiagnosticEvent('scroll-event');
    event.renderGeneration = Number(this._renderGeneration || 0);
    event.scrollTop = Number(this.scrollEl?.scrollTop || 0);
    event.renderRafOwner = Number(renderRafOwner || 0);
    event.clientHeight = Number(this.scrollEl?.clientHeight || 0);
    event.pendingRenderRafOwner = Number(renderRafOwner || 0);
    event.pendingMeasureRafOwner = Number(this._measureRaf || 0);
    event.pendingMeasureTimeout = Number(this._measureTimeout || 0);
    event.coalescedScrollCount = shouldReuseCurrent
      ? Number(event.coalescedScrollCount || 0) + 1
      : 0;
    this.diagnostics.latestScroll = event;
  }

  onScroll() {
    if (this._pinchPreview) return;
    const isOwnedStabilizationScroll = this.isPendingStabilizationScroll();
    // The user's wheel scroll, even when a restoration was taken after its wheel event.
    const isWheelScroll = !isOwnedStabilizationScroll
      && Date.now() - this._wheelIntentAt <= VIRTUAL_GRID_WHEEL_SCROLL_WINDOW_MS;
    if (isWheelScroll) this._wheelIntentAt = -Infinity;
    const ownsPendingAbsoluteRestore = Boolean(this._absoluteScrollRestore) && !isWheelScroll;
    if (!isOwnedStabilizationScroll && !ownsPendingAbsoluteRestore) {
      this._pinchSettlementAnchor = null;
      this._restingPlace = null;
      this._userScrollIntentGeneration += 1;
    }
    // A page request keeps the place the user sees, so it is made in this scroll's render frame, after the
    // rows it mounts are drawn: a row mounted above at another height than its modeled one moves that place,
    // and a place taken before it put the arriving page back where the user no longer was.
    if (!isOwnedStabilizationScroll && !ownsPendingAbsoluteRestore) this._scrollPageRequestPending = true;
    if (!isOwnedStabilizationScroll && ownsPendingAbsoluteRestore) {
      this.scrollEl.scrollLeft = this._absoluteScrollRestore.scrollLeft;
      this.scrollEl.scrollTop = this._absoluteScrollRestore.scrollTop;
      this._pendingStabilizationScroll = {
        generation: this._stabilizeGeneration,
        scrollLeft: this._absoluteScrollRestore.scrollLeft,
        scrollTop: this._absoluteScrollRestore.scrollTop,
      };
    } else if (!isOwnedStabilizationScroll) {
      this.invalidateScrollStabilization({ cancelScrollRestore: true });
    }
    if (!isOwnedStabilizationScroll && !ownsPendingAbsoluteRestore) {
      this.isScrollSettled = false;
      if (this._measureRaf) {
        cancelBrowserAnimationFrame(this._measureRaf);
        this._measureRaf = null;
      }
    }
    if (this._touchScrollGestureActive) this._touchScrollGestureHadScroll = true;
    this.scheduleSettledMeasurement();
    if (this._raf) {
      this.updateScrollDiagnostic(this._raf, true);
      return;
    }
    let renderRafOwner = 0;
    const completeScrollRender = () => {
      if (this._raf !== renderRafOwner) return false;
      if (this._scrollRenderFallbackTimer) {
        clearBrowserTimeout(this._scrollRenderFallbackTimer);
        this._scrollRenderFallbackTimer = 0;
      }
      this._activeRenderRafOwner = renderRafOwner;
      this._raf = null;
      this.recordDiagnosticEvent('render-frame-started', { renderRafOwner });
      this.render();
      this._activeRenderRafOwner = 0;
      if (this._scrollPageRequestPending && typeof loadNextRootGalleryPage === 'function') {
        this._scrollPageRequestPending = false;
        if (typeof loadPreviousRootGalleryPage === 'function') void loadPreviousRootGalleryPage();
        void loadNextRootGalleryPage();
      }
      return true;
    };
    renderRafOwner = scheduleBrowserAnimationFrame(completeScrollRender);
    this._raf = renderRafOwner;
    this._scrollRenderFallbackTimer = scheduleBrowserTimeout(() => {
      this._scrollRenderFallbackTimer = 0;
      if (this._raf !== renderRafOwner) return;
      cancelBrowserAnimationFrame(renderRafOwner);
      this.recordDiagnosticEvent('scroll-render-fallback', { renderRafOwner });
      completeScrollRender();
    }, VIRTUAL_GRID_SCROLL_RENDER_FALLBACK_MS);
    this.updateScrollDiagnostic(renderRafOwner);
  }

  clearTouchScrollGestureTarget() {
    const target = this._touchScrollGestureTarget;
    this._touchScrollGestureTarget = null;
    if (!target || typeof target.removeEventListener !== 'function') return;
    target.removeEventListener('touchend', this.onTouchScrollEnd);
    target.removeEventListener('touchcancel', this.onTouchScrollEnd);
  }

  onUserScrollIntent(event) {
    this._pinchSettlementAnchor = null;
    if (event?.type === 'pointerdown' && event.target !== this.scrollEl) return;
    if (event?.type !== 'touchstart') this._userScrollIntentGeneration += 1;
    if (event?.type === 'wheel') {
      this._wheelIntentAt = Date.now();
      if (this._measureRaf) {
        cancelBrowserAnimationFrame(this._measureRaf);
        this._measureRaf = null;
      }
      this.isScrollSettled = false;
      this.scheduleSettledMeasurement();
    }
    if (event?.type === 'touchstart') {
      const touchTarget = event.target;
      if (touchTarget !== this._touchScrollGestureTarget) {
        this.clearTouchScrollGestureTarget();
        if (
          touchTarget
          && touchTarget !== this.scrollEl
          && typeof touchTarget.addEventListener === 'function'
        ) {
          this._touchScrollGestureTarget = touchTarget;
          touchTarget.addEventListener('touchend', this.onTouchScrollEnd, { passive: true });
          touchTarget.addEventListener('touchcancel', this.onTouchScrollEnd, { passive: true });
        }
      }
      const pendingMeasurement = Boolean(this._measureRaf || this._measureTimeout);
      if (this._measureRaf) {
        cancelBrowserAnimationFrame(this._measureRaf);
        this._measureRaf = null;
      }
      if (this._measureTimeout) {
        clearBrowserTimeout(this._measureTimeout);
        this._measureTimeout = 0;
      }
      this._touchScrollGestureActive = true;
      this._touchScrollGestureHadScroll =
        this._touchScrollGestureHadScroll || pendingMeasurement;
    }
    this.invalidateScrollStabilization({ cancelScrollRestore: true });
  }

  onTouchScrollEnd(event) {
    if (Number(event?.touches?.length || 0) > 0) return;
    this.clearTouchScrollGestureTarget();
    if (!this._touchScrollGestureActive) return;
    const hadScroll = this._touchScrollGestureHadScroll;
    this._touchScrollGestureActive = false;
    this._touchScrollGestureHadScroll = false;
    if (
      hadScroll
      || this._deferredSetGroups
      || this._deferredAppends.length
      || this._deferredArtistTreeSettlement
      || this._deferredResizeOptions
    ) {
      this.scheduleSettledMeasurement();
    }
  }

  cancelSettleRecheck() {
    if (!this._settleRecheckFrame) return;
    cancelBrowserAnimationFrame(this._settleRecheckFrame);
    this._settleRecheckFrame = 0;
  }

  scheduleSettledMeasurement() {
    if (this._measureTimeout) clearBrowserTimeout(this._measureTimeout);
    this.cancelSettleRecheck();
    const readNow = typeof performance !== 'undefined' && typeof performance.now === 'function'
      ? () => performance.now()
      : null;
    const dueAt = readNow ? readNow() + VIRTUAL_GRID_SCROLL_SETTLE_MS : 0;
    const settle = () => {
      this.isScrollSettled = true;
      const deferredSetGroups = this._deferredSetGroups;
      const deferredAppends = this._deferredAppends;
      const deferredArtistTreeSettlement = this._deferredArtistTreeSettlement;
      const deferredResizeOptions = this._deferredResizeOptions;
      const deferredReflowAnchor = deferredArtistTreeSettlement
        && this._artistTreeReflowAnchor !== undefined
        ? this._artistTreeReflowAnchor
        : deferredArtistTreeSettlement || deferredResizeOptions
          ? this.captureScrollAnchor()
          : undefined;
      this._deferredArtistTreeSettlement = false;
      this._deferredResizeOptions = null;
      if (deferredSetGroups) {
        this._deferredSetGroups = null;
        this.setGroups(
          deferredSetGroups.primaryGroups,
          deferredSetGroups.familyGroups,
          deferredSetGroups.fallbackGroups,
          deferredSetGroups.options,
          deferredSetGroups.layoutConfig,
        );
      }
      if (deferredAppends.length) {
        this._deferredAppends = [];
        this.replayDeferredAppends(deferredAppends);
      }
      if (deferredArtistTreeSettlement) {
        this._artistTreeReflowAnchor = undefined;
        this.applyArtistTreeSettlement(deferredResizeOptions, deferredReflowAnchor);
        return;
      }
      if (deferredResizeOptions) {
        this.onResize({ ...deferredResizeOptions, reflowAnchor: deferredReflowAnchor });
        this.stabilizeReflowAnchor(deferredReflowAnchor);
        return;
      }
      this.keepRestingPlace();
      if (deferredSetGroups) return;
      // Renders during the scroll skipped the prefetch; the cards the user stopped on get it now.
      // A render that changes the range after measuring reschedules it for the new cards.
      this.scheduleVisibleAlbumDetailPrewarm(this.lastKey, this.scrollEl?.scrollTop);
      this.scheduleMeasureRows(true);
    };
    this._measureTimeout = scheduleBrowserTimeout(() => {
      this._measureTimeout = 0;
      if (this._touchScrollGestureActive) return;
      // A settle timer that fires late means the main thread was blocked, and the input of a
      // continuing gesture may still be queued behind it. Queued input is dispatched before the
      // next frame's callbacks, so settle there unless that input restarts the window.
      if (readNow && readNow() - dueAt > VIRTUAL_GRID_SCROLL_SETTLE_STALL_MS) {
        this._settleRecheckFrame = scheduleBrowserAnimationFrame(() => {
          this._settleRecheckFrame = 0;
          if (!this._touchScrollGestureActive) settle();
        });
        return;
      }
      settle();
    }, VIRTUAL_GRID_SCROLL_SETTLE_MS);
  }

  stabilizeReflowAnchor(anchor) {
    if (!anchor || this._resetScrollAfterMeasure) return;
    this.stabilizeScrollAfterMeasurement(anchor);
    // Reflow can virtualize the old anchor. Mount its restored row before
    // reconciling the exact trigger offset against the new card geometry.
    this.render(true);
    this.measureRenderedRows(anchor);
    this.stabilizeScrollAfterMeasurement(anchor);
  }

  applyArtistTreeSettlement(resizeOptions = null, preservedAnchor = undefined) {
    const anchor = preservedAnchor === undefined
      ? this.captureScrollAnchor()
      : preservedAnchor;
    if (resizeOptions) this.onResize({ ...resizeOptions, reflowAnchor: anchor });
    this.onResize({ artistTreeSettlement: true, reflowAnchor: anchor });
    this.stabilizeReflowAnchor(anchor);
    this.dropScrollAnchorVisualPhase();
    const kept = this._artistTreeFoldAnchor;
    if (kept?.anchor === anchor) {
      kept.top = this.anchoredCardTop(anchor);
      if (kept.top === null) this._artistTreeFoldAnchor = null;
    }
  }

  // The mounted album card a captured anchor names, or null.
  anchoredCard(anchor) {
    if (!anchor?.albumKey) return null;
    return Array.from(this.containerEl.querySelectorAll('[data-open-tracklist="1"][data-album-key]'))
      .find(element => element.getAttribute('data-album-key') === anchor.albumKey
        && this.getRenderedSectionOccurrenceKey(element, this.containerEl) === anchor.sectionOccurrenceKey)
      ?.closest('.album-card') || null;
  }

  // The anchored album card's top in the gallery's viewport, or null when it is not mounted.
  anchoredCardTop(anchor) {
    const card = this.anchoredCard(anchor);
    return card ? card.getBoundingClientRect().top - this.scrollEl.getBoundingClientRect().top : null;
  }

  // Folds in a row keep one anchor (owner 2026-12-12, Sandbox1 recording: "When I collapse/expand in a sequence on a
  // scrolled down gallery I end up at the top of the gallery with time"). Each fold kept the first card of the top
  // row still; in the other column count that card sits further along a row that starts earlier, so the next fold
  // anchored an earlier card and every collapse and expand moved the gallery up a row. While the last fold's anchor
  // is still where that fold left it, the next fold anchors the same card at the same place, so folding back returns
  // the gallery to where it was. Once the gallery has moved, the next fold anchors the top card on screen again.
  resumeArtistTreeFoldAnchor() {
    const kept = this._artistTreeFoldAnchor;
    const top = this.anchoredCardTop(kept?.anchor);
    if (top === null || Math.abs(top - kept.top) > 0.5) return null;
    return { ...kept.anchor, scrollTop: Number(this.scrollEl.scrollTop || 0), startOffsetTop: top };
  }

  // The fold settles on a whole-pixel scroll offset with no sub-pixel phase left on the gallery (owner 2026-12-11):
  // the anchor's restore adds to the phase already there, so a phase kept after one motion grew with the next. The
  // anchor lands within half a pixel of its place, where the fold preview's last frame put it. Half a pixel keeps the
  // offset the browser already shows, the one that last frame drew.
  dropScrollAnchorVisualPhase() {
    const phase = Number(this._scrollAnchorVisualPhase || 0);
    if (!phase) return;
    this.applyScrollAnchorVisualPhase(0);
    const wholePixels = Math.sign(phase) * Math.ceil(Math.abs(phase) - 0.5);
    if (wholePixels) this.scrollEl.scrollTop = Number(this.scrollEl.scrollTop || 0) - wholePixels;
    const pending = this._pendingStabilizationScroll;
    if (pending?.generation === this._stabilizeGeneration) pending.scrollTop = Number(this.scrollEl.scrollTop || 0);
  }

  onArtistTreeToggleStarting(event) {
    // A toggle during the motion starts over from the restored settled DOM. The settle the drawer was waiting for
    // belongs to the toggle this one replaces, which the drawer cancels.
    if (this._pinchPreview?.fold?.tail) this._pinchPreview.fold.tail.drawn = null;
    if (this._pinchPreview?.fold) this.finishPinchPreview(this.columns, { cancelled: true });
    const anchor = this.resumeArtistTreeFoldAnchor() || this.captureScrollAnchor({ requireVisibleTrigger: true });
    this._artistTreeReflowAnchor = anchor;
    this._artistTreeFoldAnchor = anchor?.albumKey ? { anchor, top: anchor.startOffsetTop ?? anchor.offsetTop } : null;
    this.beginArtistTreeFoldPreview(this._artistTreeReflowAnchor, event?.detail?.railWidth);
  }

  // Owner 2026-12-07: the desktop artist tree's fold and expand resize the gallery continuously, as a phone pinch
  // does, instead of squeezing the current columns and redrawing at the end. The pinch preview moves every mounted
  // card from its place in the current layout to its place in the layout the settled reflow draws at the new
  // width, keeping the anchored album still; each frame follows the panel's animated edge (--compact-rail-width).
  beginArtistTreeFoldPreview(anchor, railWidth) {
    const { from, to } = railWidth || {};
    const mode = state?.gallery?.mainState?.view || state?.view?.gallery_display_mode;
    if (this._pinchPreview || !anchor?.albumKey || anchor.anchorBox !== 'card'
      || !Number.isFinite(from) || !Number.isFinite(to) || from === to
      || !(window.innerWidth > 900) || !['cards', 'covers'].includes(mode)
      || window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches
      || this._touchScrollGestureActive || !this.isScrollSettled || !this.hasMeasurableScrollSurface()) return false;
    const card = this.anchoredCard(anchor);
    const anchorSection = this.sectionByRenderedKey?.get(anchor.sectionOccurrenceKey);
    const cardIdentity = card?.getAttribute('data-gallery-card-key');
    if (!anchorSection?.group?.albums?.some(album => getAlbumCardNodeIdentity(album) === cardIdentity)) return false;
    const width = Math.max(1, this.scrollEl.clientWidth - 4);
    const finalWidth = Math.max(1, width + from - to);
    const final = this.resolveColumnGeometry(finalWidth);
    this.invalidateScrollStabilization({ cancelScrollRestore: true });
    const preview = {
      fold: { from, to }, progress: 0, mode, anchorKey: this.getAlbumCardNodeCacheKey(card),
      anchor: { ...anchor, scrollLeft: 0, artworkInset: 0, artworkTrim: 0, artworkFraction: 0 },
      endpoints: [
        { columns: this.columns, width, cardWidth: card.getBoundingClientRect().width },
        {
          columns: final.columns,
          width: finalWidth,
          cardWidth: Math.min(final.cardTrackWidth, (finalWidth - (final.columns - 1) * this.columnGap) / final.columns),
        },
      ],
      sectionByKey: new Map([[anchor.sectionOccurrenceKey, anchorSection]]), blocksByColumns: new Map(),
      styles: new Map(), added: [], cards: new Map(), bodyHeights: new Map(), headerHeights: new Map(),
      inlineMargins: new Map(), frame: 0, prepared: false,
    };
    this._pinchPreview = preview;
    this.preparePinchPreview(preview);
    this.drawPinchPreview(preview);
    this.scheduleArtistTreeFoldFrame(preview);
    return true;
  }

  scheduleArtistTreeFoldFrame(preview) {
    preview.frame = scheduleBrowserAnimationFrame(() => {
      preview.frame = 0;
      if (this._pinchPreview !== preview) return;
      const { from, to, tail } = preview.fold;
      if (tail) {
        // The motion's last frames, after the edge has settled (finishArtistTreeFoldMotion).
        if (!tail.remaining.length) {
          const { drawn } = tail;
          tail.drawn = null;
          drawn?.();
          return;
        }
        const left = tail.remaining.shift();
        preview.progress = 1 - tail.gap * left;
        preview.fold.shiftScale = left;
      } else {
        const rail = Number.parseFloat(window.getComputedStyle?.(document.documentElement)
          ?.getPropertyValue?.('--compact-rail-width'));
        if (Number.isFinite(rail)) preview.progress = Math.max(0, Math.min(1, (rail - from) / (to - from)));
      }
      this.drawPinchPreview(preview);
      this.scheduleArtistTreeFoldFrame(preview);
    });
  }

  onArtistTreeSettled() {
    if (this._pinchPreview?.fold) this.finishPinchPreview(this.columns, { cancelled: true });
    if (this._touchScrollGestureActive || !this.isScrollSettled) {
      this._deferredArtistTreeSettlement = true;
      this.recordDiagnosticEvent('artist-tree-settlement-deferred', {
        touchGestureActive: this._touchScrollGestureActive,
      });
      return;
    }
    this._deferredArtistTreeSettlement = false;
    const preservedAnchor = this._artistTreeReflowAnchor;
    this._artistTreeReflowAnchor = undefined;
    this.applyArtistTreeSettlement(null, preservedAnchor);
  }

  // The panel's edge finishes its transition between two frames, so the fold's last drawn frame can fall short of
  // the final layout. A card that changes rows travels a row's height while the anchored one is held still by the
  // scroll offset, so that shortfall moved every other card a pixel or two at the settled reflow (owner 2026-12-11).
  // The drawer asks this before it announces artist-tree-settled (shell-navigation-drawer.js,
  // setArtistTreeFoldMotionFinisher): the preview then finishes the rest itself, easing out over three more frames to
  // the final layout and handing its sub-pixel remainder back to the whole-pixel scroll offset the settled
  // gallery takes, and calls `drawn` on the frame after, where the drawer announces and the reflow runs. A preview
  // that ends otherwise calls it as it ends (finishPinchPreview). Returns whether `drawn` will be called; a hidden
  // page draws no frames, so it is not, and the drawer announces at once.
  finishArtistTreeFoldMotion(drawn) {
    const preview = this._pinchPreview;
    if (!preview?.fold || preview.fold.tail || document.visibilityState === 'hidden'
      || (preview.progress >= 1 && !preview.shift)) return false;
    preview.fold.tail = { gap: 1 - preview.progress, remaining: [0.5, 0.2, 0], drawn };
    if (!preview.frame) this.scheduleArtistTreeFoldFrame(preview);
    return true;
  }

  // Size notifications share one frame, which lays the gallery out again only when its width changed since the
  // last layout. The artist-tree fold resizes the gallery on every frame of its motion and draws it through its own
  // preview and settlement, so its notifications add neither a frame nor a width read (a forced layout) to that
  // motion. A hidden gallery waits.
  onScrollSurfaceResize() {
    if (this._scrollSurfaceResizeFrame || isArtistTreeTransitioning() || this._pinchPreview?.fold) return;
    this._scrollSurfaceResizeFrame = scheduleBrowserAnimationFrame(() => {
      this._scrollSurfaceResizeFrame = 0;
      if (isArtistTreeTransitioning() || this._pinchPreview?.fold) return;
      const width = Number(this.scrollEl.clientWidth) || 0;
      if (width <= 0 || Math.max(1, width - 4) === this._layoutWidth) return;
      this.onResize();
    });
  }

  onResize(options = {}) {
    this.applyScrollResetAtFirstLayout();
    if (this._pinchPreview) {
      if (typeof cancelMobileGalleryPinch === 'function') cancelMobileGalleryPinch();
      this.finishPinchPreview(this.columns, { cancelled: true });
    }
    const deferredSetGroups = this._deferredSetGroups;
    if (deferredSetGroups && this.hasMeasurableScrollSurface()) {
      this._deferredSetGroups = null;
      this.setGroups(
        deferredSetGroups.primaryGroups,
        deferredSetGroups.familyGroups,
        deferredSetGroups.fallbackGroups,
        deferredSetGroups.options,
        deferredSetGroups.layoutConfig,
      );
      return;
    }
    if (this._touchScrollGestureActive || !this.isScrollSettled) {
      this._deferredResizeOptions = { ...options };
      this.recordDiagnosticEvent('resize-deferred', {
        touchGestureActive: this._touchScrollGestureActive,
      });
      return;
    }
    this._deferredResizeOptions = null;
    if (isArtistTreeTransitioning() && !options.artistTreeSettlement) return;
    // The card at the top of the gallery keeps its place through the new layout, unless the caller passes the
    // anchor it restores itself afterwards (`reflowAnchor`). At the top there is nothing above the viewport to
    // shift, so no anchor is taken and the new layout is not rendered a second time to restore it.
    const anchor = 'reflowAnchor' in options || !(this.scrollEl?.scrollTop > 0) ? null : this.captureScrollAnchor();
    this.lastKey = '';
    const before = { layoutWidthBefore: this._layoutWidth, columnsBefore: this.columns, cardTrackWidthBefore: this.cardTrackWidth };
    if (this.recalculate(options) === false) return;
    this.recordDiagnosticEvent('resize-applied', {
      ...before, layoutWidth: this._layoutWidth, columns: this.columns, cardTrackWidth: this.cardTrackWidth,
    });
    this.render(true);
    this.scheduleMeasureRows(true);
    this.stabilizeReflowAnchor(anchor);
  }

  render(force = false, options = {}) {
    if (this._pinchPreview) return;
    if (this._albumCardPointerGestureActive || this._albumCardPointerReleaseRaf) {
      const deferredMeasurementAnchor = Object.prototype.hasOwnProperty.call(
        this._deferredPointerGestureRender || {},
        'measurementAnchor',
      )
        ? { measurementAnchor: this._deferredPointerGestureRender.measurementAnchor }
        : {};
      this._deferredPointerGestureRender = {
        force: Boolean(force),
        options: { ...options },
        renderRafOwner: Number(
          this._activeRenderRafOwner
          || this._deferredPointerGestureRender?.renderRafOwner
          || 0,
        ),
        ...deferredMeasurementAnchor,
      };
      return;
    }
    const viewportTop = this.scrollEl.scrollTop;
    const latestScroll = this.diagnostics.latestScroll;
    const settledScrollRenderRafOwner = (
      Number(latestScroll?.renderGeneration || 0) === Number(this._renderGeneration || 0)
      && Math.abs(Number(latestScroll?.scrollTop || 0) - Number(viewportTop || 0)) <= 2
    )
      ? Number(latestScroll?.renderRafOwner || 0)
      : 0;
    const renderRafOwner = Number(
      this._activeRenderRafOwner || settledScrollRenderRafOwner || 0,
    );
    const viewportBottom = viewportTop + this.scrollEl.clientHeight;
    const start = Math.max(0, viewportTop - this.overscanPx);
    const end = viewportBottom + this.overscanPx;
    const configuredBufferSections = Number.isInteger(this.bufferSectionsOverride)
      ? this.bufferSectionsOverride
      : this.bufferSections;
    const effectiveBufferSections = String(state?.view?.selected_artist || '').trim()
      ? Math.max(3, configuredBufferSections)
      : configuredBufferSections;
    // Sections are laid out top-down, so the first one reaching the window is
    // found by binary search instead of scanning from the top of the gallery.
    let firstIndex = -1;
    for (let low = 0, high = this.sections.length - 1; low <= high;) {
      const middle = (low + high) >> 1;
      if (this.sections[middle].bottom >= start) {
        firstIndex = middle;
        high = middle - 1;
      } else {
        low = middle + 1;
      }
    }
    if (firstIndex === -1) firstIndex = 0;
    let lastIndex = this.sections.length - 1;
    for (let i = firstIndex; i < this.sections.length; i += 1) {
      if (this.sections[i].top > end) {
        lastIndex = Math.max(firstIndex, i - 1);
        break;
      }
    }

    firstIndex = Math.max(0, firstIndex - effectiveBufferSections);
    lastIndex = Math.min(this.sections.length - 1, lastIndex + effectiveBufferSections);

    const visible = this.sections.slice(firstIndex, lastIndex + 1);
    const visibleRanges = visible
      .map((section) => {
        const range = this.getVisibleBlockRange(section, start, end);
        return range ? `${section.sectionKey}:${range.firstIndex}:${range.lastIndex}` : `${section.sectionKey}:label`;
      })
      .join('|');
    const keyOfRange = () => `${firstIndex}:${lastIndex}:${this.columns}:${this.totalHeight}:${visibleRanges}`;
    const rangeKey = keyOfRange();
    if (!force && rangeKey === this.lastKey) {
      const skippedRender = {
        bottomSpacerHeight: Number.parseFloat(this.bottomSpacerEl?.style?.height || '0') || 0,
        end,
        firstIndex,
        force: false,
        lastIndex,
        rangeKey,
        renderGeneration: Number(this._renderGeneration || 0),
        renderRafOwner,
        start,
        topSpacerHeight: Number.parseFloat(this.topSpacerEl?.style?.height || '0') || 0,
        viewportBottom,
        viewportTop,
        visibleRanges,
      };
      this.diagnostics.latestRender = skippedRender;
      this.recordDiagnosticEvent('render-skipped-unchanged-range', skippedRender);
      return;
    }
    this.lastKey = rangeKey;

    // A scroll draws rows the gallery has not measured yet at their real height, and one above the view that is
    // taller than its estimate would push the view down. The card in view is held across such a draw.
    const heldCard = !force && this.drawsUnmeasuredRowAboveView(visible, start, end, viewportTop)
      ? this.captureCardInView()
      : null;
    this.topSpacerEl.style.height = `${visible.length ? visible[0].top : 0}px`;
    const bottomHeight = visible.length
      ? Math.max(0, Math.max(this.totalHeight, this._heldContentBottom) - visible[visible.length - 1].bottom)
      : 0;
    this.bottomSpacerEl.style.height = `${bottomHeight}px`;
    let foundFirstRenderedArtistSection = false;
    this.patchRenderedSections(visible.map((section) => {
      const isFirstRenderedArtistSection = section.kind === 'artist' && !foundFirstRenderedArtistSection;
      if (isFirstRenderedArtistSection) {
        foundFirstRenderedArtistSection = true;
      }
      return {
        key: this.getRenderedSectionKey(section),
        html: this.renderSection(section, start, end, {
          isFirstRenderedArtistSection,
          viewportTop,
          viewportBottom,
        }),
      };
    }), {
      preserveExistingChildren: Boolean(options.preserveExistingChildren),
    });
    if (typeof keepGalleryArtistInfoAnchorAfterRedraw === 'function') keepGalleryArtistInfoAnchorAfterRedraw();
    this.activateGalleryCoverImages(this.containerEl);
    if (heldCard) {
      this.keepDrawnRowHeights();
      this.lastKey = keyOfRange();
      this.holdCardInView(heldCard);
    }
    if (
      typeof galleryCoverLoadScheduler !== 'undefined'
      && typeof galleryCoverLoadScheduler.pruneObsoleteConsumerTasks === 'function'
    ) {
      galleryCoverLoadScheduler.pruneObsoleteConsumerTasks(this._coverLoadGeneration);
    }
    this.scheduleSelectedFamilyCoverPrefetch();
    this.primeVisibleCoverImages();
    this.scheduleMeasureRows(force);
    const completedRender = {
      bottomSpacerHeight: bottomHeight,
      end,
      firstIndex,
      force: Boolean(force),
      lastIndex,
      rangeKey,
      renderGeneration: Number(this._renderGeneration || 0),
      renderRafOwner,
      sections: visible.map((section) => {
        const range = this.getVisibleBlockRange(section, start, end);
        return {
          bottom: Number(section.bottom || 0),
          firstBlockIndex: range?.firstIndex ?? null,
          headerHeight: Number(section.headerHeight || this.sectionHeaderHeight || 0),
          key: String(section.sectionKey || section.title || ''),
          lastBlockIndex: range?.lastIndex ?? null,
          top: Number(section.top || 0),
        };
      }),
      start,
      topSpacerHeight: visible.length ? Number(visible[0].top || 0) : 0,
      viewportBottom,
      viewportTop,
      visibleRanges,
    };
    this.diagnostics.latestRender = completedRender;
    this.recordDiagnosticEvent('render-completed', completedRender);
    this.scheduleVisibleAlbumDetailPrewarm(rangeKey, viewportTop);
  }

  primeVisibleCoverImages() {
    if (!(this.scrollEl instanceof HTMLElement) || !(this.containerEl instanceof HTMLElement)) {
      return;
    }
    const scrollRect = this.scrollEl.getBoundingClientRect();
    let promotedCoverCount = 0;
    this.containerEl.querySelectorAll('.cover img').forEach((image) => {
      if (!(image instanceof HTMLImageElement)) return;
      const rect = image.getBoundingClientRect();
      if (!(rect.width > 0 && rect.height > 0)) return;
      if (rect.bottom <= scrollRect.top || rect.top >= scrollRect.bottom) return;
      image.setAttribute('data-gallery-cover-priority', 'visible');
      const productionUrl = String(image.getAttribute('data-production-cover-src') || '').trim();
      if (
        productionUrl
        && typeof galleryCoverLoadScheduler !== 'undefined'
        && typeof galleryCoverLoadScheduler.promote === 'function'
      ) {
        galleryCoverLoadScheduler.promote(productionUrl, 'visible');
      }
      if (promotedCoverCount >= MAX_PRIORITY_VISIBLE_COVER_IMAGES) return;
      promotedCoverCount += 1;
      image.loading = 'eager';
      image.setAttribute('loading', 'eager');
      image.decoding = 'async';
      image.setAttribute('fetchpriority', 'high');
    });
  }

  isTrackModalOpenOrPending() {
    if (String(state?.ui?.pendingTrackModalLoadAlbumKey || '').trim()) {
      return true;
    }
    return Boolean(document?.body?.classList?.contains?.('modal-open'));
  }

  activateGalleryCoverImages(rootEl = this.containerEl) {
    if (typeof fitGalleryCardEditions === 'function') fitGalleryCardEditions(rootEl);
    if (typeof syncGalleryCardMetadataMotion === 'function') syncGalleryCardMetadataMotion(rootEl);
    if (typeof fitMetadataPillLists === 'function') fitMetadataPillLists(rootEl);
    if (!rootEl || typeof rootEl.querySelectorAll !== 'function') return;
    const images = Array.from(rootEl.querySelectorAll('img[data-gallery-cover-src]'));
    images.sort((left, right) => (
      Number(right.getAttribute('data-gallery-cover-priority') === 'visible')
      - Number(left.getAttribute('data-gallery-cover-priority') === 'visible')
    ));
    images.forEach((image) => {
      if (!(image instanceof HTMLImageElement)) return;
      const productionUrl = String(image.getAttribute('data-gallery-cover-src') || '').trim();
      if (!productionUrl || image.getAttribute('data-gallery-cover-loading') === '1') return;
      const startupDisplayUrl = typeof takeStartupDecodedGalleryCover === 'function'
        ? takeStartupDecodedGalleryCover(productionUrl)
        : '';
      if (startupDisplayUrl) {
        // The startup preview already decoded this cover: show it now, and still store it for later visits.
        image.removeAttribute('data-gallery-cover-src');
        image.loading = 'eager';
        image.setAttribute('src', startupDisplayUrl);
        if (typeof galleryCoverLoadScheduler !== 'undefined') {
          galleryCoverLoadScheduler.enqueue(productionUrl, {
            generation: this._coverLoadGeneration,
            priority: 'background',
          });
        }
        return;
      }
      image.setAttribute('data-gallery-cover-loading', '1');
      image.removeAttribute('data-gallery-cover-src');
      if (typeof galleryCoverLoadScheduler !== 'undefined') {
        galleryCoverLoadScheduler.enqueue(productionUrl, {
          generation: this._coverLoadGeneration,
          image,
          priority: String(image.getAttribute('data-gallery-cover-priority') || 'near'),
        });
      } else if (typeof loadGalleryCoverPreviewImage === 'function') {
        loadGalleryCoverPreviewImage(image, productionUrl);
      } else {
        image.setAttribute('src', productionUrl);
      }
    });
    if (rootEl === this.containerEl && typeof releaseStartupDecodedGalleryCovers === 'function') {
      releaseStartupDecodedGalleryCovers();
    }
  }

  scheduleSelectedFamilyCoverPrefetch() {
    if (typeof galleryCoverLoadScheduler === 'undefined') return;
    if (this._familyPrefetchScheduledCoverLoadGeneration === this._coverLoadGeneration) return;
    this._familyPrefetchScheduledCoverLoadGeneration = this._coverLoadGeneration;
    const urls = new Set();
    if (String(state?.view?.selected_artist || '').trim()) {
      this._selectedFamilyCoverUrls.forEach((productionUrl) => urls.add(productionUrl));
    }
    if (typeof galleryCoverLoadScheduler.reconcileFamilyPrefetch === 'function') {
      galleryCoverLoadScheduler.reconcileFamilyPrefetch(urls, {
        generation: this._coverLoadGeneration,
      });
      return;
    }
    urls.forEach((productionUrl) => galleryCoverLoadScheduler.enqueue(productionUrl, {
      generation: this._coverLoadGeneration,
      priority: 'background',
    }));
  }

  getRenderedSectionKey(section) {
    if (section.kind === 'label') {
      return `label:${section.title || ''}`;
    }
    return `artist:${section.sectionKey || ''}`;
  }

  createRenderedSectionNode(record) {
    if (!record || !document?.createElement) return null;
    const scratch = document.createElement('div');
    scratch.innerHTML = String(record.html || '').trim();
    const node = scratch.firstElementChild || null;
    if (!node) return null;
    if (node.dataset) {
      node.dataset.virtualSectionKey = record.key;
    } else {
      node.setAttribute('data-virtual-section-key', record.key);
    }
    return node;
  }

  getRenderedSectionOccurrenceKey(element, rootEl = null) {
    const section = typeof element?.closest === 'function'
      ? element.closest('[data-virtual-section-key]')
      : null;
    return String(
      section?.dataset?.virtualSectionKey
      || section?.getAttribute?.('data-virtual-section-key')
      || rootEl?.dataset?.virtualSectionKey
      || rootEl?.getAttribute?.('data-virtual-section-key')
      || '',
    ).trim();
  }

  getAlbumCardNodeCacheKey(card, rootEl = null) {
    const identity = String(card?.getAttribute?.('data-gallery-card-key') || '').trim();
    if (!identity) return '';
    const sectionKey = this.getRenderedSectionOccurrenceKey(card, rootEl);
    return sectionKey ? `${sectionKey}\u0000${identity}` : identity;
  }

  rememberRenderedAlbumCards(rootEl) {
    if (!rootEl || typeof rootEl.querySelectorAll !== 'function') return;
    rootEl.querySelectorAll('.album-card[data-gallery-card-key]').forEach((card) => {
      const cacheKey = this.getAlbumCardNodeCacheKey(card, rootEl);
      const coverImage = typeof card?.querySelector === 'function' ? card.querySelector('.cover img') : null;
      const hasDecodedCover = coverImage instanceof HTMLImageElement
        && Boolean(coverImage.complete)
        && Number(coverImage.naturalWidth || 0) > 0;
      const hasPendingCover = coverImage instanceof HTMLImageElement
        && coverImage.getAttribute('data-cover-visual-state') === 'pending'
        && coverImage.getAttribute('data-gallery-cover-loading') === '1';
      if (!cacheKey || (!hasDecodedCover && !hasPendingCover)) return;
      this.albumCardNodeCache.delete(cacheKey);
      this.albumCardNodeCache.set(cacheKey, card);
      while (this.albumCardNodeCache.size > MAX_RETAINED_ALBUM_CARD_NODES) {
        const oldestPendingIdentity = [...this.albumCardNodeCache.entries()].find(([, cachedCard]) => {
          const cachedCover = cachedCard?.querySelector?.('.cover img');
          return cachedCover instanceof HTMLImageElement
            && (!cachedCover.complete || Number(cachedCover.naturalWidth || 0) <= 0);
        })?.[0];
        const evictionIdentity = oldestPendingIdentity || this.albumCardNodeCache.keys().next().value;
        if (!evictionIdentity) break;
        this.albumCardNodeCache.delete(evictionIdentity);
      }
    });
  }

  releaseDetachedAlbumCardAncestors() {
    // Retain decoded/in-flight cover pixels, not the rest of each removed card.
    for (const card of this.albumCardNodeCache.values()) {
      if (card.isConnected !== false) continue;
      if (card.parentNode) card.remove();
      const retainedCover = card.querySelector?.('.cover');
      if (!retainedCover || typeof card.replaceChildren !== 'function') continue;
      card.replaceChildren(retainedCover);
      card.setAttribute?.('data-gallery-card-cover-only', '1');
    }
  }

  reuseRenderedAlbumCards(nextRoot) {
    if (!nextRoot || typeof nextRoot.querySelectorAll !== 'function') return;
    nextRoot.querySelectorAll('.album-card[data-gallery-card-key]').forEach((nextCard) => {
      const cacheKey = this.getAlbumCardNodeCacheKey(nextCard, nextRoot);
      const renderKey = String(nextCard?.getAttribute?.('data-gallery-card-render-key') || '');
      const retainedCard = cacheKey ? this.albumCardNodeCache.get(cacheKey) : null;
      if (
        !retainedCard
        || retainedCard === nextCard
        || String(retainedCard?.getAttribute?.('data-gallery-card-render-key') || '') !== renderKey
      ) {
        return;
      }
      const retainedImage = retainedCard.querySelector?.('img[data-production-cover-src]');
      refreshRetainedAlbumCardActions(retainedCard, nextCard);
      if (retainedCard.getAttribute?.('data-gallery-card-cover-only') === '1') {
        const retainedCover = retainedCard.querySelector?.('.cover');
        const nextCover = nextCard.querySelector?.('.cover');
        if (
          !retainedCover
          || typeof nextCover?.replaceWith !== 'function'
          || typeof retainedCard.replaceChildren !== 'function'
          || typeof nextCard.replaceWith !== 'function'
        ) {
          this.albumCardNodeCache.delete(cacheKey);
          return;
        }
        nextCover.replaceWith(retainedCover);
        retainedCard.replaceChildren(...Array.from(nextCard.childNodes || []));
        retainedCard.removeAttribute?.('data-gallery-card-cover-only');
        nextCard.replaceWith(retainedCard);
      } else {
        if (typeof nextCard.replaceWith !== 'function') return;
        nextCard.replaceWith(retainedCard);
      }
      this.albumCardNodeCache.delete(cacheKey);
      this.albumCardNodeCache.set(cacheKey, retainedCard);
      const productionUrl = String(retainedImage?.getAttribute?.('data-production-cover-src') || '').trim();
      const retainedImageDecoded = retainedImage instanceof HTMLImageElement
        && Boolean(retainedImage.complete)
        && Number(retainedImage.naturalWidth || 0) > 0;
      if (productionUrl && !retainedImageDecoded) {
        retainedImage.setAttribute('data-gallery-cover-src', productionUrl);
        retainedImage.removeAttribute('data-gallery-cover-loading');
      }
    });
  }

  reuseMatchingMountedAlbumCards(existingRoot, nextRoot) {
    if (
      !existingRoot
      || !nextRoot
      || typeof existingRoot.querySelectorAll !== 'function'
      || typeof nextRoot.querySelectorAll !== 'function'
    ) {
      return;
    }
    const existingCardsByIdentity = new Map();
    existingRoot.querySelectorAll('.album-card[data-gallery-card-key]').forEach((card) => {
      const identity = String(card?.getAttribute?.('data-gallery-card-key') || '').trim();
      if (identity && !existingCardsByIdentity.has(identity)) {
        existingCardsByIdentity.set(identity, card);
      }
    });
    nextRoot.querySelectorAll('.album-card[data-gallery-card-key]').forEach((nextCard) => {
      const identity = String(nextCard?.getAttribute?.('data-gallery-card-key') || '').trim();
      const existingCard = identity ? existingCardsByIdentity.get(identity) : null;
      const renderKey = String(nextCard?.getAttribute?.('data-gallery-card-render-key') || '');
      if (
        !existingCard
        || existingCard === nextCard
        || typeof nextCard.replaceWith !== 'function'
      ) {
        return;
      }
      if (String(existingCard?.getAttribute?.('data-gallery-card-render-key') || '') !== renderKey) {
        if (existingCard.attributes && nextCard.attributes) {
          const nextAttributeNames = new Set(
            Array.from(nextCard.attributes).map((attribute) => attribute.name),
          );
          Array.from(existingCard.attributes).forEach((attribute) => {
            if (!nextAttributeNames.has(attribute.name)) {
              existingCard.removeAttribute(attribute.name);
            }
          });
          Array.from(nextCard.attributes).forEach((attribute) => {
            existingCard.setAttribute(attribute.name, attribute.value);
          });
        }
        carryDecodedAlbumCardCover(existingCard, nextCard, (root) => this.activateGalleryCoverImages(root));
        if (typeof existingCard.replaceChildren === 'function' && nextCard.childNodes) {
          existingCard.replaceChildren(...Array.from(nextCard.childNodes));
        } else {
          existingCard.innerHTML = nextCard.innerHTML;
        }
      }
      refreshRetainedAlbumCardActions(existingCard, nextCard);
      nextCard.replaceWith(existingCard);
      existingCardsByIdentity.delete(identity);
    });
  }

  hasMatchingMountedAlbumCardIdentity(existingRoot, nextRoot) {
    if (
      !existingRoot
      || !nextRoot
      || typeof existingRoot.querySelectorAll !== 'function'
      || typeof nextRoot.querySelectorAll !== 'function'
    ) {
      return false;
    }
    const existingIdentities = new Set(
      Array.from(existingRoot.querySelectorAll('.album-card[data-gallery-card-key]'))
        .map((card) => String(card?.getAttribute?.('data-gallery-card-key') || '').trim())
        .filter(Boolean),
    );
    return Array.from(nextRoot.querySelectorAll('.album-card[data-gallery-card-key]'))
      .some((card) => existingIdentities.has(
        String(card?.getAttribute?.('data-gallery-card-key') || '').trim(),
      ));
  }

  renderedSectionNodesMatch(existingNode, nextNode) {
    if (!existingNode || !nextNode) return false;
    if (typeof existingNode.isEqualNode === 'function') {
      return existingNode.isEqualNode(nextNode);
    }
    return (
      String(existingNode.tagName || '').toLowerCase() === String(nextNode.tagName || '').toLowerCase()
      && String(existingNode.innerHTML || '') === String(nextNode.innerHTML || '')
    );
  }

  updateRenderedSectionNode(existingNode, nextNode, record) {
    if (
      !existingNode
      || !nextNode
      || String(existingNode.tagName || '').toLowerCase()
        !== String(nextNode.tagName || '').toLowerCase()
    ) {
      return false;
    }
    this.reuseMatchingMountedAlbumCards(existingNode, nextNode);
    this.reuseRenderedAlbumCards(nextNode);
    if (existingNode.attributes && nextNode.attributes) {
      const nextAttributeNames = new Set(
        Array.from(nextNode.attributes).map((attribute) => attribute.name),
      );
      Array.from(existingNode.attributes).forEach((attribute) => {
        if (!nextAttributeNames.has(attribute.name)) {
          existingNode.removeAttribute(attribute.name);
        }
      });
      Array.from(nextNode.attributes).forEach((attribute) => {
        existingNode.setAttribute(attribute.name, attribute.value);
      });
    } else if (existingNode.dataset) {
      existingNode.dataset.virtualSectionKey = record.key;
    } else if (typeof existingNode.setAttribute === 'function') {
      existingNode.setAttribute('data-virtual-section-key', record.key);
    }
    if (typeof existingNode.replaceChild === 'function' && nextNode.childNodes) {
      // Only the children whose markup changed are swapped: an unchanged heading stays the mounted element,
      // so a render after row measurement keeps its focus and never detaches it (FTC-SEARCH-NAV-020).
      const currentChildren = Array.from(existingNode.childNodes);
      const nextChildren = Array.from(nextNode.childNodes);
      nextChildren.forEach((child, index) => {
        const current = currentChildren[index];
        if (!current) existingNode.appendChild(child);
        else if (!current.isEqualNode(child)) existingNode.replaceChild(child, current);
      });
      currentChildren.slice(nextChildren.length).forEach((child) => child.remove());
    } else if (
      typeof existingNode.replaceChildren === 'function'
      && nextNode.childNodes
    ) {
      existingNode.replaceChildren(...Array.from(nextNode.childNodes));
    } else {
      existingNode.innerHTML = nextNode.innerHTML;
    }
    return true;
  }

  patchRenderedSections(records, options = {}) {
    // A gallery with nothing to show (Sources or Artist Family selection, unreachable view, artist
    // without albums in the selected sources) keeps its notice through every repaint.
    if (!records.length && this.emptyStateHtml && this.containerEl) {
      this.containerEl.innerHTML = this.emptyStateHtml;
      return;
    }
    // An uninitialized model must not clear the server-rendered startup preview.
    if (this._renderGeneration === 0 && !records.length) return;
    if (
      !this.containerEl
      || typeof this.containerEl.appendChild !== 'function'
      || !('children' in this.containerEl)
      || typeof document?.createElement !== 'function'
    ) {
      this.containerEl.innerHTML = records.map((record) => record.html).join('');
      this.releaseDetachedAlbumCardAncestors();
      return;
    }
    this.rememberRenderedAlbumCards(this.containerEl);
    const preserveExistingChildren = Boolean(
      options.preserveExistingChildren
      || this._preserveExistingChildrenGeneration === this._renderGeneration
    );
    const existingChildren = Array.from(this.containerEl.children || []);
    const existingByKey = new Map();
    existingChildren.forEach((child) => {
      const key = child?.dataset?.virtualSectionKey || child?.getAttribute?.('data-virtual-section-key') || '';
      if (key) existingByKey.set(key, child);
    });
    const usedExistingChildren = new Set();
    const nextChildren = [];
    records.forEach((record, index) => {
      const existing = existingByKey.get(record.key);
      const nextNode = this.createRenderedSectionNode(record);
      if (
        existing
        && !usedExistingChildren.has(existing)
        && this.renderedSectionNodesMatch(existing, nextNode)
      ) {
        usedExistingChildren.add(existing);
        nextChildren.push(existing);
        return;
      }
      if (
        existing
        && !usedExistingChildren.has(existing)
        && this.hasMatchingMountedAlbumCardIdentity(existing, nextNode)
        && this.updateRenderedSectionNode(existing, nextNode, record)
      ) {
        usedExistingChildren.add(existing);
        nextChildren.push(existing);
        return;
      }
      if (preserveExistingChildren) {
        const preservedNode = (
          existing && !usedExistingChildren.has(existing)
            ? existing
            : existingChildren[index]
        );
        if (
          !usedExistingChildren.has(preservedNode)
          && this.updateRenderedSectionNode(preservedNode, nextNode, record)
        ) {
          usedExistingChildren.add(preservedNode);
          nextChildren.push(preservedNode);
          return;
        }
      }
      if (nextNode) {
        this.reuseRenderedAlbumCards(nextNode);
        nextChildren.push(nextNode);
      }
    });
    if (!nextChildren.length && records.length) {
      this.containerEl.innerHTML = records.map((record) => record.html).join('');
      this.releaseDetachedAlbumCardAncestors();
      return;
    }
    Array.from(this.containerEl.children || []).forEach((child) => {
      if (!nextChildren.includes(child) && typeof child.remove === 'function') {
        child.remove();
      }
    });
    // The leading sections already in place are not moved: moving one detaches it, and a focused control inside
    // loses focus. From the first one out of place, the rest are appended in order.
    let inPlace = true;
    nextChildren.forEach((child, index) => {
      inPlace = inPlace && this.containerEl.children[index] === child;
      if (!inPlace) this.containerEl.appendChild(child);
    });
    this.rememberRenderedAlbumCards(this.containerEl);
    this.releaseDetachedAlbumCardAncestors();
  }

  scheduleMeasureRows(force = false) {
    if (this._pinchPreview) return;
    if (!force && !this.isScrollSettled) {
      this.recordDiagnosticEvent('measure-request-skipped-scrolling', { force: false });
      return;
    }
    if (this._measureRaf) {
      this.recordDiagnosticEvent('measure-request-coalesced', {
        force: Boolean(force),
        pendingMeasureRafOwner: Number(this._measureRaf || 0),
      });
      return;
    }
    let measureRafOwner = 0;
    measureRafOwner = scheduleBrowserAnimationFrame(() => {
      if (this._measureRaf !== measureRafOwner) return;
      this._activeMeasureRafOwner = measureRafOwner;
      this._measureRaf = null;
      this.recordDiagnosticEvent('measure-frame-started', { measureRafOwner });
      this.measureRenderedRows();
      this._activeMeasureRafOwner = 0;
    });
    this._measureRaf = measureRafOwner;
    this.recordDiagnosticEvent('measure-requested', {
      force: Boolean(force),
      measureRafOwner,
    });
  }

  stabilizeScrollAfterMeasurement(anchor) {
    const preservedAbsoluteScroll = (
      this._absoluteScrollRestore?.renderGeneration === this._renderGeneration
    )
      ? this._absoluteScrollRestore
      : null;
    this.invalidateScrollStabilization({
      preserveAbsoluteScroll: Boolean(preservedAbsoluteScroll),
    });
    const stabilizeGeneration = this._stabilizeGeneration;
    const renderGeneration = this._renderGeneration;
    const resetScroll = this._resetScrollAfterMeasure;
    this._resetScrollAfterMeasure = false;
    const stabilize = () => {
      if (
        stabilizeGeneration !== this._stabilizeGeneration
        || renderGeneration !== this._renderGeneration
      ) return;
      if (resetScroll) {
        this.applyScrollAnchorVisualPhase(0);
        this.scrollEl.scrollTop = 0;
      } else if (
        preservedAbsoluteScroll
        && this._absoluteScrollRestore === preservedAbsoluteScroll
      ) {
        this.scrollEl.scrollLeft = preservedAbsoluteScroll.scrollLeft;
        this.scrollEl.scrollTop = preservedAbsoluteScroll.scrollTop;
      } else {
        const previousScrollTop = Number(this.scrollEl.scrollTop || 0);
        this.restoreScrollAnchor(anchor);
        if (anchor?.albumKey && Math.abs(Number(this.scrollEl.scrollTop || 0) - previousScrollTop) > 1) {
          this.render(true);
          this.restoreScrollAnchor(anchor);
        }
      }
      this._pendingStabilizationScroll = {
        generation: stabilizeGeneration,
        scrollLeft: Number(this.scrollEl?.scrollLeft || 0),
        scrollTop: Number(this.scrollEl?.scrollTop || 0),
      };
      this.primeVisibleCoverImages();
    };
    stabilize();
    const stabilizedScroll = this._pendingStabilizationScroll;
    this._stabilizeRaf = scheduleBrowserAnimationFrame(() => {
      if (stabilizeGeneration !== this._stabilizeGeneration) return;
      this._stabilizeRaf = null;
      if (this._pendingStabilizationScroll !== stabilizedScroll) return;
      const from = Number(this.scrollEl.scrollTop || 0);
      this.scrollEl.scrollLeft = stabilizedScroll.scrollLeft;
      this.scrollEl.scrollTop = stabilizedScroll.scrollTop;
      if (Math.abs(Number(this.scrollEl.scrollTop || 0) - from) > 1) {
        this.recordDiagnosticEvent('stabilization-scroll-reapplied', { from });
      }
      this.primeVisibleCoverImages();
    });
  }

  // Takes the real height of every drawn row not measured yet into its section's row heights.
  readDrawnRowHeights() {
    const changedSections = new Set();
    const rowMeasurements = [];
    const rows = this.containerEl.querySelectorAll('.album-row[data-section-key][data-block-index]');
    rows.forEach((rowEl) => {
      const sectionKey = rowEl.getAttribute('data-section-key');
      const blockIndex = Number(rowEl.getAttribute('data-block-index'));
      const section = this.sectionByKey.get(sectionKey);
      if (!section || !Array.isArray(section.blockHeights) || Number.isNaN(blockIndex)) return;
      const measureKey = Array.isArray(section.blockMeasureKeys) ? String(section.blockMeasureKeys[blockIndex] || '') : '';
      if (measureKey && Array.isArray(section.measuredBlockKeys) && section.measuredBlockKeys[blockIndex] === measureKey) {
        rowMeasurements.push({
          blockIndex,
          measureKeyPresent: Boolean(measureKey),
          measuredHeight: null,
          modeledHeight: Number(section.blockHeights[blockIndex] || 0),
          sectionKey: String(sectionKey || ''),
          skipped: true,
        });
        return;
      }
      const measured = rowEl.getBoundingClientRect().height;
      rowMeasurements.push({
        blockIndex,
        measureKeyPresent: Boolean(measureKey),
        measuredHeight: measured,
        modeledHeight: Number(section.blockHeights[blockIndex] || 0),
        sectionKey: String(sectionKey || ''),
        skipped: false,
      });
      if (!Array.isArray(section.measuredBlockKeys)) {
        section.measuredBlockKeys = [];
      }
      section.measuredBlockKeys[blockIndex] = measureKey;
      if (measured > 0 && Math.abs((section.blockHeights[blockIndex] || 0) - measured) >= (1 / 64)) {
        section.blockHeights[blockIndex] = measured;
        changedSections.add(section);
      }
    });
    return { rows, changedSections, rowMeasurements };
  }

  // A row drawn by a scroll takes its real height at once. Left at its estimate until the scroll rests, a taller one
  // that leaves the window first would leave a space of the estimated height, and the view would jump by the rest.
  // The rows not drawn keep their estimates, so the space above the drawn ones stays what it is.
  keepDrawnRowHeights() {
    const { changedSections, rowMeasurements } = this.readDrawnRowHeights();
    changedSections.forEach((section) => this.reflowSectionBlocks(section));
    this.recordDiagnosticEvent('drawn-rows-measured', { rowMeasurements: rowMeasurements.slice(0, 32) });
  }

  measureRenderedRows(reflowAnchor = undefined) {
    if (this._pinchPreview) return;
    if (!this.hasMeasurableScrollSurface()) return;
    const absoluteScrollActive = (
      this._absoluteScrollRestore?.renderGeneration === this._renderGeneration
    );
    const preservedAnchor = absoluteScrollActive
      ? null
      : reflowAnchor === undefined ? this._pinchSettlementAnchor || this.captureScrollAnchor() : reflowAnchor;
    const { rows, changedSections, rowMeasurements } = this.readDrawnRowHeights();
    const changed = changedSections.size > 0;
    const measurement = {
      changed,
      renderGeneration: Number(this._renderGeneration || 0),
      rowMeasurements: rowMeasurements.slice(0, 32),
      scrollTop: Number(this.scrollEl?.scrollTop || 0),
      topSpacerHeight: Number.parseFloat(this.topSpacerEl?.style?.height || '0') || 0,
      bottomSpacerHeight: Number.parseFloat(this.bottomSpacerEl?.style?.height || '0') || 0,
    };
    this.diagnostics.latestMeasurement = measurement;
    this.recordDiagnosticEvent('measure-completed', measurement);
    if (!changed) {
      this._pinchSettlementAnchor = null;
      this._resetScrollAfterMeasure = false;
      return;
    }
    if (
      typeof startupMetrics !== 'undefined'
      && startupMetrics
      && typeof startupMetrics.markOnce === 'function'
    ) {
      startupMetrics.markOnce('startup_grid_reconcile_started', {
        rowCount: rows.length,
      });
    }
    this.lastKey = '';
    if (this._layoutRowEstimateFromMeasurement && !this._layoutRowEstimateMeasured) {
      // The first measured row replaces the estimate of every unmeasured section.
      // Height reconciliation must retain the layout that produced these measurements.
      this.recalculate({ preserveColumnGeometry: true });
    } else {
      changedSections.forEach(section => this.reflowMeasuredSection(section));
    }
    const latestScroll = this.diagnostics.latestScroll;
    const measurementRenderRafOwner = (
      Number(latestScroll?.renderGeneration || 0) === Number(this._renderGeneration || 0)
      && Math.abs(Number(latestScroll?.scrollTop || 0) - Number(this.scrollEl?.scrollTop || 0)) <= 2
    )
      ? Number(latestScroll?.renderRafOwner || 0)
      : 0;
    const previousActiveRenderRafOwner = this._activeRenderRafOwner;
    if (measurementRenderRafOwner) {
      this._activeRenderRafOwner = measurementRenderRafOwner;
    }
    try {
      this.render(true, { preserveExistingChildren: true });
    } finally {
      this._activeRenderRafOwner = previousActiveRenderRafOwner;
    }
    if (
      typeof startupMetrics !== 'undefined'
      && startupMetrics
      && typeof startupMetrics.markOnce === 'function'
    ) {
      startupMetrics.markOnce('startup_grid_reconcile_complete', {
        rowCount: rows.length,
      });
      if (typeof startupMetrics.schedulePaintMark === 'function') {
        startupMetrics.schedulePaintMark('startup_grid_reconcile_paint', () => ({
          renderedSectionCount: document.querySelectorAll('#artist-groups .artist-section').length,
        }));
      }
    }
    if (this._deferredPointerGestureRender) {
      this._deferredPointerGestureRender.measurementAnchor = preservedAnchor;
    } else {
      this.stabilizeScrollAfterMeasurement(preservedAnchor);
    }
  }

  // Whether the window to draw holds a row above the view that has not been measured: only the window's own rows
  // above the view are looked at.
  drawsUnmeasuredRowAboveView(visible, start, end, viewportTop) {
    return visible.some((section) => {
      const range = this.getVisibleBlockRange(section, start, end);
      if (!range) return false;
      const contentTop = section.top + this.sectionHeaderHeight;
      for (let index = range.firstIndex; index <= range.lastIndex; index += 1) {
        if (contentTop + (section.blockOffsets[index] || 0) >= viewportTop) return false;
        const measureKey = String(section.blockMeasureKeys?.[index] || '');
        if (!measureKey || section.measuredBlockKeys?.[index] !== measureKey) return true;
      }
      return false;
    });
  }

  // The first card showing in the view, and where it stands on screen. After a jump (the scroll bar, End) the cards
  // still drawn are the ones left behind, none of them in view: there is nothing to hold then.
  captureCardInView() {
    const view = this.scrollEl.getBoundingClientRect();
    for (const card of this.containerEl.querySelectorAll('.album-card[data-gallery-card-key]')) {
      const { top, bottom } = card.getBoundingClientRect();
      if (bottom < view.top + 1) continue;
      if (top >= view.bottom) return null;
      return {
        cardKey: card.getAttribute('data-gallery-card-key'),
        sectionOccurrenceKey: this.getRenderedSectionOccurrenceKey(card, this.containerEl),
        top,
      };
    }
    return null;
  }

  // Puts that card back where it stood, by the scroll position alone. The target is kept inside the scroll range, so
  // at the gallery's end the content settles against the end. What the browser rounds off the scroll position is
  // the whole visual phase afterwards: an earlier remainder is taken into the target, never added to.
  holdCardInView(held) {
    const card = Array.from(this.containerEl.querySelectorAll('.album-card[data-gallery-card-key]')).find((candidate) => (
      candidate.getAttribute('data-gallery-card-key') === held.cardKey
      && this.getRenderedSectionOccurrenceKey(candidate, this.containerEl) === held.sectionOccurrenceKey
    ));
    const moved = card ? card.getBoundingClientRect().top - held.top : 0;
    if (Math.abs(moved) < 1 / 64) return;
    const phase = Number(this._scrollAnchorVisualPhase || 0);
    this.applyScrollAnchorVisualPhase(0);
    this.applyAnchoredScrollTop(Number(this.scrollEl.scrollTop || 0) - phase + moved);
  }

  getVisibleBlockRange(section, start, end) {
    if (section.kind !== 'artist') return null;
    const blocks = Array.isArray(section.blocksData) ? section.blocksData : [];
    if (!blocks.length) {
      return {
        firstIndex: 0,
        lastIndex: -1,
        topSpacerHeight: 0,
        bottomSpacerHeight: 0,
      };
    }
    const contentTop = section.top + this.sectionHeaderHeight;
    const keepSelectedPrimaryMounted = section.sectionType === 'primary'
      && String(state?.view?.selected_artist || '').trim();
    const localStart = keepSelectedPrimaryMounted ? 0 : Math.max(0, start - contentTop);
    const localEnd = keepSelectedPrimaryMounted
      ? Number(section.blocksHeight || 0)
      : Math.max(0, end - contentTop);
    let firstIndex = 0;
    while (
      firstIndex < blocks.length
      && ((section.blockOffsets[firstIndex] || 0) + (section.blockHeights[firstIndex] || 0)) < localStart
    ) {
      firstIndex += 1;
    }
    let lastIndex = Math.max(firstIndex, 0);
    while (
      lastIndex < blocks.length - 1
      && (section.blockOffsets[lastIndex + 1] || 0) <= localEnd
    ) {
      lastIndex += 1;
    }
    firstIndex = Math.max(0, Math.min(firstIndex, blocks.length - 1));
    lastIndex = Math.max(firstIndex, Math.min(lastIndex, blocks.length - 1));
    // The flex container supplies the gap beside each spacer itself.
    const topSpacerHeight = Math.max(0, (section.blockOffsets[firstIndex] || 0) - (firstIndex > 0 ? this.rowGap : 0));
    const lastBlockBottom = (section.blockOffsets[lastIndex] || 0) + (section.blockHeights[lastIndex] || 0);
    const bottomSpacerHeight = Math.max(
      0,
      (section.blocksHeight || 0) - lastBlockBottom - (lastIndex < blocks.length - 1 ? this.rowGap : 0),
    );
    return { firstIndex, lastIndex, topSpacerHeight, bottomSpacerHeight };
  }

  renderSection(section, start, end, options = {}) {
    const layoutConfig = this.getLayoutConfig();
    const renderAlbumHtml = typeof layoutConfig.renderAlbumHtml === 'function'
      ? layoutConfig.renderAlbumHtml
      : albumCardHtml;
    if (section.kind === 'label') return buildGalleryDividerHtml(section);
    const group = section.group;
    const blocks = Array.isArray(section.blocksData) ? section.blocksData : [];
    const visibleRange = this.getVisibleBlockRange(section, start, end);
    const startIndex = visibleRange ? visibleRange.firstIndex : 0;
    const endIndex = visibleRange ? visibleRange.lastIndex : (blocks.length - 1);
    const topSpacer = visibleRange?.topSpacerHeight
      ? `<div class="artist-rows-spacer" style="height:${visibleRange.topSpacerHeight}px;"></div>`
      : '';
    const bottomSpacer = visibleRange?.bottomSpacerHeight
      ? `<div class="artist-rows-spacer" style="height:${visibleRange.bottomSpacerHeight}px;"></div>`
      : '';
    const rowBlocks = blocks.slice(startIndex, endIndex + 1).map((block, visibleIndex) => {
      const blockIndex = startIndex + visibleIndex;
      if (block.kind === 'subheading') {
                const count = Math.max(0, Number(block.count || 0));
                const countLabel = `${count} ${count === 1 ? 'album' : 'albums'}`;
                return `<div class="artist-subsection-label${block.nested ? ' artist-subsection-label--nested' : ''}" data-heading="${block.heading || 0}"><span class="artist-subsection-title">${escapeHtml(block.title || 'Non-Album Tracks')}</span><span class="gallery-divider__line" aria-hidden="true"></span><span class="artist-subsection-count">${escapeHtml(countLabel)}</span></div>`;
      }
      const blockTop = Number(section.top || 0) + Number(section.blockOffsets?.[blockIndex] || 0);
      const blockBottom = blockTop + Number(section.blockHeights?.[blockIndex] || 0);
      const visible = blockBottom >= Number(options.viewportTop || 0)
        && blockTop <= Number(options.viewportBottom || 0);
      const coverPriority = visible
        ? 'visible'
        : section.sectionType === 'primary' && String(state?.view?.selected_artist || '').trim()
          ? 'background'
          : 'near';
      const rowColumns = this.columns;
      return `
        <div class="album-row" data-section-key="${escapeHtml(section.sectionKey)}" data-block-index="${blockIndex}" style="grid-template-columns:${buildAlbumRowGridTemplate(rowColumns, this.cardTrackWidth)};justify-content:start;">
          ${Array.isArray(block.albums) ? block.albums.map((album) => (
            renderAlbumHtml(album, { coverPriority, displayMode: state?.gallery?.mainState?.view })
          )).join('') : ''}
        </div>
      `;
    }).join('');

    return `
      <section class="artist-section ${section.sectionType}">
        ${this.sectionHeaderHeight > 0 ? buildFamilyArtistHeaderHtml({ artist: group.artist_display || group.artist, infoArtist: group.artist, series: group.series, displayName: galleryGroupCardArtistNames(group), albumCount: group.albums.length, artistMusicBrainzProblem: getGalleryArtistMusicBrainzStatus(group).problem, artistMusicBrainzState: getGalleryArtistMusicBrainzStatus(group).state }) : ''}
        <div class="artist-rows">${topSpacer}${rowBlocks}${bottomSpacer}</div>
      </section>
    `;
  }
}

const virtualGrid = new VirtualArtistGrid();
// The settled layout after a side bar move waits while the gallery is still being scrolled.
function isGallerySettlementPostponed() { return Boolean(virtualGrid._deferredArtistTreeSettlement); }

function buildArtistSectionRowsHtml(
  albums,
  columns,
  layoutConfig = CARD_GALLERY_LAYOUT_CONFIG,
  cardTrackWidth = resolveGalleryCardWidth(layoutConfig),
) {
  const safeAlbums = Array.isArray(albums) ? albums : [];
  if (!safeAlbums.length) {
    return '';
  }
  const renderAlbumHtml = typeof layoutConfig?.renderAlbumHtml === 'function'
    ? layoutConfig.renderAlbumHtml
    : albumCardHtml;
  const rows = [];
  const safeColumns = Math.max(1, Number(columns) || 1);
  for (let start = 0; start < safeAlbums.length; start += safeColumns) {
    rows.push(safeAlbums.slice(start, start + safeColumns));
  }
  return rows.map((rowAlbums) => `
    <div class="album-row" style="grid-template-columns:${buildAlbumRowGridTemplate(safeColumns, cardTrackWidth)};justify-content:start;">
      ${rowAlbums.map((album) => renderAlbumHtml(album)).join('')}
    </div>
  `).join('');
}

function buildArtistSectionHtml(
  group,
  sectionType,
  columns,
  layoutConfig = CARD_GALLERY_LAYOUT_CONFIG,
  cardTrackWidth = resolveGalleryCardWidth(layoutConfig),
) {
  const safeGroup = group && typeof group === 'object' ? group : {};
  const albums = Array.isArray(safeGroup.albums) ? safeGroup.albums : [];
  const showHeader = virtualGrid.showArtistSectionHeaders;
  return `
    <section class="artist-section ${sectionType}">
      ${showHeader ? buildFamilyArtistHeaderHtml({ artist: safeGroup.artist_display || safeGroup.artist || 'Artist', infoArtist: safeGroup.artist, series: safeGroup.series, displayName: galleryGroupCardArtistNames(safeGroup), albumCount: albums.length, artistMusicBrainzProblem: getGalleryArtistMusicBrainzStatus(safeGroup).problem, artistMusicBrainzState: getGalleryArtistMusicBrainzStatus(safeGroup).state }) : ''}
      <div class="artist-rows">${buildArtistSectionRowsHtml(albums, columns, layoutConfig, cardTrackWidth)}</div>
    </section>
  `;
}

function renderArtistGroupsMarkupFallback(
  primaryGroups,
  familyGroups,
  fallbackGroups,
  columns,
  layoutConfig = CARD_GALLERY_LAYOUT_CONFIG,
  cardTrackWidth = resolveGalleryCardWidth(layoutConfig),
) {
  const renderedPrimaryGroups = buildDisplayGroups(primaryGroups);
  const renderedFamilyGroups = buildDisplayGroups(familyGroups);
  const renderedFallbackGroups = buildDisplayGroups(fallbackGroups);
  const renderedGroups = renderedPrimaryGroups.length || renderedFamilyGroups.length
    ? [...renderedPrimaryGroups, ...renderedFamilyGroups]
    : [...renderedFallbackGroups];
  rebuildAlbumIndex(renderedGroups);
  if (virtualGrid.topSpacerEl?.style) {
    virtualGrid.topSpacerEl.style.height = '0px';
  }
  if (virtualGrid.bottomSpacerEl?.style) {
    virtualGrid.bottomSpacerEl.style.height = '0px';
  }
  return [
    ...renderedPrimaryGroups.map((group) => buildArtistSectionHtml(group, 'primary', columns, layoutConfig, cardTrackWidth)),
    ...(renderedFamilyGroups.length ? [buildGalleryDividerHtml({ label: 'Family', albumCount: renderedFamilyGroups.reduce((total, group) => total + group.albums.length, 0) })] : []),
    ...renderedFamilyGroups.map((group) => buildArtistSectionHtml(group, 'family', columns, layoutConfig, cardTrackWidth)),
    ...(!renderedPrimaryGroups.length && !renderedFamilyGroups.length
      ? renderedFallbackGroups.map((group) => buildArtistSectionHtml(group, 'all', columns, layoutConfig, cardTrackWidth))
      : []),
  ].join('');
}

function resolveGalleryRendererMode(mode) {
  const normalized = String(mode || '').trim().toLowerCase();
  return normalized === 'covers' || normalized === 'list' ? normalized : 'cards';
}

function getGalleryModeConfig(mode) {
  const normalizedMode = resolveGalleryRendererMode(mode);
  switch (normalizedMode) {
    case 'covers':
      return { mode: 'covers', renderer: renderArtistGroupsCardMode, layoutConfig: CARD_GALLERY_LAYOUT_CONFIG };
    case 'list':
      return { mode: 'list', renderer: renderArtistGroupsCardMode, layoutConfig: CARD_GALLERY_LAYOUT_CONFIG };
    case 'cards':
    default:
      return { mode: 'cards', renderer: renderArtistGroupsCardMode, layoutConfig: CARD_GALLERY_LAYOUT_CONFIG };
  }
}

function renderArtistGroupsCardMode(displayGroupState = {}, fallbackGroups = [], options = {}, layoutConfig = CARD_GALLERY_LAYOUT_CONFIG) {
  const primaryGroups = Array.isArray(displayGroupState.primaryGroups) ? displayGroupState.primaryGroups : [];
  const familyGroups = Array.isArray(displayGroupState.familyGroups) ? displayGroupState.familyGroups : [];
  const safeFallbackGroups = Array.isArray(fallbackGroups) ? fallbackGroups : [];
  const hasRenderableGroups = Boolean(
    primaryGroups.length
    || familyGroups.length
    || safeFallbackGroups.length
  );

  try {
    virtualGrid.setGroups(
      primaryGroups,
      familyGroups,
      safeFallbackGroups,
      options,
      layoutConfig,
    );
  } catch (_error) {
    if (!hasRenderableGroups || !virtualGrid.containerEl) {
      throw _error;
    }
  }

  if (!hasRenderableGroups || !virtualGrid.containerEl) {
    return;
  }
  const renderedChildCount = Array.isArray(virtualGrid.containerEl.children)
    ? virtualGrid.containerEl.children.length
    : Number(virtualGrid.containerEl.childElementCount || 0);
  const existingMarkup = String(virtualGrid.containerEl.innerHTML || '').trim();
  if (renderedChildCount > 0 || existingMarkup) {
    return;
  }
  virtualGrid.containerEl.innerHTML = renderArtistGroupsMarkupFallback(
    primaryGroups,
    familyGroups,
    safeFallbackGroups,
    virtualGrid.columns,
    layoutConfig,
    virtualGrid.cardTrackWidth,
  );
}

function getGalleryModeRenderer(mode) {
  return getGalleryModeConfig(mode).renderer;
}

function renderArtistGroups(options = {}) {
  // Home hides the gallery; restore its visibility before measuring virtual rows.
  if (typeof syncMobileHome === 'function') syncMobileHome();
  const model = getFilteredGalleryMainModel();
  const mainState = state.gallery.mainState;
  const modeConfig = getGalleryModeConfig(mainState.view);
  const emptySelectionMessage = galleryEmptySourcesMessage({
    mainState,
    view: state.view,
    albumCount: model.totals.albumCount,
    hydrationPending: Boolean(state.gallery.pendingSourceHydrationCategories),
  }) || (mainState.familySelectionExplicit === true && mainState.familyArtists.length === 0
    ? 'Select at least one artist in Artist Family.'
    : '');
  let emptyStateHtml = '';
  if (emptySelectionMessage) emptyStateHtml = buildGalleryEmptySelectionHtml(emptySelectionMessage);
  else if (state.ui?.galleryUnreachable) emptyStateHtml = buildGalleryUnreachableHtml(state.ui.galleryUnreachable);
  else if (
    String(state.view.selected_artist || '').trim() && model.totals.albumCount === 0
    && activeGallerySourceCategories(mainState).length < 3
  ) emptyStateHtml = buildGallerySourceFilterEmptyHtml();
  if (virtualGrid) virtualGrid.emptyStateHtml = emptyStateHtml;
  const renderOptions = {
    ...options,
    // An Album Top shows its albums alone, or under their artists. A series shows its albums alone.
    showArtistSectionHeaders: String(state.view.selected_album_top || '').trim()
      ? Boolean(state.view.album_top?.group_artists) && state.view.album_top.order === 'artist'
      : !String(state.view.selected_series || '').trim()
        && (!String(state.view.selected_artist || '').trim() || hasGalleryArtistFamily()),
  };
  modeConfig.renderer(
    { primaryGroups: model.primaryGroups, familyGroups: model.familyGroups },
    model.fallbackGroups,
    renderOptions,
    modeConfig.layoutConfig,
  );
  if (emptyStateHtml && virtualGrid.containerEl) {
    rebuildAlbumIndex([]);
    virtualGrid.containerEl.innerHTML = emptyStateHtml;
  }
  if (typeof updateGalleryMainChrome === 'function' && typeof document?.querySelector === 'function') updateGalleryMainChrome();
}
