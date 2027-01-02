import { VISIBLE_ALBUM_YEAR_PATTERN } from '../helpers/visibleAlbumMetadata.js';
import { startPaintedFrames } from '../helpers/paintedFrames.js';
import { AlbumCard } from './albumCard.js';
import { BasePage } from './basePage.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import {
  getProductionViewObserver,
  hasAppliedCanonicalArtistSurface,
  hasStableDomEvidence,
  matchesAccumulatedRootProjection,
  readAppliedAlbumTargetEvidence,
} from '../helpers/productionViewObserver.js';

function exactNormalizedText(value) {
  const escaped = String(value || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^\\s*${escaped.replace(/\\s+/g, '\\s+')}\\s*$`, 'u');
}

export function parseArtistAlbumCount(value) {
  const normalized = String(value || '').trim();
  const match = normalized.match(/^(\d+)\s+albums?$/u);
  if (!match) {
    throw new Error(`Expected an exact visible artist album count, received: ${normalized || '<empty>'}.`);
  }
  const albumCount = Number(match[1]);
  if (!Number.isSafeInteger(albumCount)) {
    throw new Error(`Visible artist album count is outside the safe integer range: ${match[1]}.`);
  }
  return albumCount;
}

export function readAppliedGalleryProjectionSnapshot(target = {}) {
  const view = state.view || {};
  const expectedArtist = String(target.artist || '').trim();
  const expectedAlbum = String(target.album || '').trim();
  const compactTarget = Boolean(expectedArtist || expectedAlbum);
  const compactGroups = (groups) => {
    if (!compactTarget) return groups;
    return (Array.isArray(groups) ? groups : []).flatMap((group) => {
      const artist = String(group?.artist || group?.artist_display || '').trim();
      if (expectedArtist && artist !== expectedArtist) return [];
      const albums = (Array.isArray(group?.albums) ? group.albums : []).filter((album) => (
        !expectedAlbum
        || String(album?.name || album?.title || '').trim() === expectedAlbum
      ));
      if (expectedAlbum && !albums.length) {
        return expectedArtist ? [{ ...group, albums: [] }] : [];
      }
      return [{ ...group, albums }];
    });
  };
  return {
    artist_groups: compactGroups(view.artist_groups),
    primary_artist_groups: compactGroups(view.primary_artist_groups),
    family_artist_groups: compactGroups(view.family_artist_groups),
    gallery_page: view.gallery_page,
    query: view.query,
    selected_artist: view.selected_artist,
    gallery_scope: view.gallery_scope,
    visible_library_categories: view.visible_library_categories,
    related_filter_artists: view.related_filter_artists,
    primary_filter_active: view.primary_filter_active,
    busy: Boolean(state.busy),
    pendingViewTransition: Boolean(state.ui?.pendingViewTransition),
    viewRevision: Number(state.ui?.viewStateRevision || 0),
    surface: typeof resolveViewSurface === 'function'
      ? resolveViewSurface(view)
      : String(view.surface_request || 'albums'),
    locationQuery: new URL(window.location.href).searchParams.get('q') || '',
    locationArtist: new URL(window.location.href).searchParams.get('artist') || '',
    authoritativeMountedFamily: Boolean(view.selected_artist)
      && typeof buildOptimisticSidebarArtistSelectionGroups === 'function'
      && buildOptimisticSidebarArtistSelectionGroups(view.selected_artist)?.skipFetch === true,
  };
}

// Which way the gallery's own layout places an album row from the viewport: -1 above, 1 below,
// 0 in view or not laid out (an artist the loaded pages do not hold yet).
export function readModeledAlbumDirection({ artist, album, year, galleryScrollSelector }) {
  const gallery = document.querySelector(galleryScrollSelector);
  const section = typeof virtualGrid === 'undefined' ? null : virtualGrid?.artistSectionByName?.get(artist);
  if (!(gallery instanceof HTMLElement) || !section) return 0;
  const blockIndex = (Array.isArray(section.blocksData) ? section.blocksData : []).findIndex((block) => (
    (Array.isArray(block?.albums) ? block.albums : []).some((entry) => (
      String(entry?.name || entry?.title || '').trim() === album
      && (!year || String(entry?.display_year || entry?.year || '').trim() === year)
    ))
  ));
  if (blockIndex < 0) return 0;
  const top = Number(section.top || 0) + Number(section.blockOffsets?.[blockIndex] || 0);
  const bottom = top + Number(section.blockHeights?.[blockIndex] || 0);
  if (bottom <= gallery.scrollTop) return -1;
  return top >= gallery.scrollTop + gallery.clientHeight ? 1 : 0;
}

// True once the requested movement from priorPosition has settled in a committed render. With a finite
// priorRenderGeneration (the latest completed render's generation when priorPosition was read), it returns
// 'superseded' instead of waiting forever when a committed render of another generation (a data re-render such as a
// post-save gallery refresh) has moved the gallery on its own so the movement from the stale priorPosition is not
// met: the caller measures again from the committed position. The settled criteria are the same either way.
export function hasSettledVirtualGalleryRender(args = {}) {
  const gallery = document.querySelector(args.galleryScrollSelector);
  if (!(gallery instanceof HTMLElement)) return false;
  const priorPosition = Number(args.priorPosition || 0);
  const expectedDirection = Number(args.expectedDirection || 1);
  const movement = gallery.scrollTop - priorPosition;
  const hasRequestedMovement = expectedDirection > 0 ? movement > 1 : movement < -1;
  const maxScrollTop = Math.max(0, gallery.scrollHeight - gallery.clientHeight);
  let movementMet = true;
  if (Number.isFinite(args.targetScrollTop)) {
    const target = Math.max(0, Math.min(maxScrollTop, args.targetScrollTop));
    if (expectedDirection > 0 ? gallery.scrollTop < target : gallery.scrollTop > target) movementMet = false;
  }
  const reachedRequestedBoundary = expectedDirection > 0
    ? gallery.scrollTop >= maxScrollTop - 2
    : gallery.scrollTop <= 2;
  const hasCommittedExtentGrowth = args.allowExtentExpansion === true
    && expectedDirection > 0
    && Number.isFinite(args.previousMaxScrollTop)
    && maxScrollTop > args.previousMaxScrollTop + 2
    && Math.abs(movement) <= 1;
  if (!hasRequestedMovement && !reachedRequestedBoundary && !hasCommittedExtentGrowth) movementMet = false;
  const diagnostics = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  const latestScroll = diagnostics?.latestScroll;
  const latestRender = diagnostics?.latestRender;
  const scrollRenderOwner = Number(latestScroll?.renderRafOwner || 0);
  const completedRenderOwner = Number(latestRender?.renderRafOwner || 0);
  const renderGeneration = Number(latestRender?.renderGeneration || 0);
  const renderCommitted = scrollRenderOwner > 0
    && completedRenderOwner === scrollRenderOwner
    && renderGeneration === Number(latestScroll?.renderGeneration || 0)
    && Math.abs(Number(latestScroll?.scrollTop || 0) - gallery.scrollTop) <= 2
    && Math.abs(Number(latestRender?.viewportTop || 0) - gallery.scrollTop) <= 2;
  if (!renderCommitted) return false;
  if (movementMet) return true;
  return Number.isFinite(args.priorRenderGeneration) && renderGeneration !== args.priorRenderGeneration
    ? 'superseded'
    : false;
}

export function hasSettledVirtualGalleryMeasurement(args = {}) {
  const gallery = document.querySelector(args.galleryScrollSelector);
  if (!(gallery instanceof HTMLElement)) return false;
  const diagnostics = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  const latestScroll = diagnostics?.latestScroll;
  const latestRender = diagnostics?.latestRender;
  const latestMeasurement = diagnostics?.latestMeasurement;
  const renderGeneration = Number(latestRender?.renderGeneration || 0);
  const scrollRenderOwner = Number(latestScroll?.renderRafOwner || 0);
  if (args.atCurrentWidth) {
    // A new gallery width is laid out a frame or two after the resize (a ResizeObserver, then an animation frame),
    // and that layout moves the scroll position to keep the top card in place. Until the grid has applied a layout
    // at the gallery's current width and measured it since, that move is still to come.
    const resize = diagnostics?.lastByType?.['resize-applied'];
    const measured = diagnostics?.lastByType?.['measure-completed'];
    if (!resize || Number(resize.layoutWidth) !== Math.max(1, gallery.clientWidth - 4)
      || !(Number(measured?.sequence || 0) > Number(resize.sequence || 0))) return false;
  }
  return Boolean(latestMeasurement)
    && latestMeasurement.changed === false
    && scrollRenderOwner > 0
    && Number(latestRender?.renderRafOwner || 0) === scrollRenderOwner
    && Number(latestScroll?.renderGeneration || 0) === renderGeneration
    && Number(latestMeasurement?.renderGeneration || 0) === renderGeneration
    && Math.abs(Number(latestScroll?.scrollTop || 0) - gallery.scrollTop) <= 2
    && Math.abs(Number(latestRender?.viewportTop || 0) - gallery.scrollTop) <= 2
    && Math.abs(Number(latestMeasurement?.scrollTop || 0) - gallery.scrollTop) <= 2;
}

// Follows the wheels of a scroll toward the previous gallery page, one at a time (FTC-GALLERY-NAV-031). The grid's
// scroll listener starts that page's request, so this listener, added after it, sees each scroll once the app has
// decided. It only reads: `expectWheel` names the position the next wheel must reach.
export function watchPreviousPageWheels({ galleryScrollSelector }) {
  const gallery = document.querySelector(galleryScrollSelector);
  const lastSequence = () => Number(globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__?.events?.at(-1)?.sequence || 0);
  const watch = {
    previousCursor: String(state.view?.gallery_page?.previous_cursor || ''),
    targetScrollTop: null,
    appliedSequence: 0,
    expectWheel(distance) {
      watch.targetScrollTop = Math.max(0, gallery.scrollTop - distance);
      watch.appliedSequence = null;
    },
    stop() { gallery.removeEventListener('scroll', onScroll); },
  };
  const onScroll = () => {
    if (watch.appliedSequence === null && gallery.scrollTop <= watch.targetScrollTop + 2) {
      watch.appliedSequence = lastSequence();
    }
  };
  gallery.addEventListener('scroll', onScroll, { passive: true });
  return watch;
}

// False while the last wheel's scroll is not applied, or no request has started and the app may still start one
// from it: the scroll's render, its settle timer (which draws held pages and may request the next) and the
// measurement after that are all still due. Then 'requested' or 'settled', read in one page turn.
export function readPreviousPageWheelOutcome({ galleryScrollSelector, watch }) {
  if (watch.appliedSequence === null) return false;
  const inFlight = typeof rootGalleryPageRequest === 'undefined' ? null : rootGalleryPageRequest;
  if (String(inFlight?.cursor || '') === watch.previousCursor
    || String(state.view?.gallery_page?.previous_cursor || '') !== watch.previousCursor) return 'requested';
  const gallery = document.querySelector(galleryScrollSelector);
  const { latestScroll, latestRender, latestMeasurement, lastByType } = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  const generation = Number(latestRender?.renderGeneration || 0);
  const settled = latestMeasurement?.changed === false
    && Number(latestMeasurement.renderGeneration || 0) === generation
    && Number(lastByType?.['measure-completed']?.sequence || 0) > watch.appliedSequence
    && Number(latestScroll?.renderGeneration || 0) === generation
    && Number(latestScroll?.renderRafOwner || 0) === Number(latestRender?.renderRafOwner || 0)
    && Math.abs(Number(latestScroll?.scrollTop || 0) - gallery.scrollTop) <= 2
    && Math.abs(Number(latestRender?.viewportTop || 0) - gallery.scrollTop) <= 2;
  return settled ? 'settled' : false;
}

function readDecodedProductionCardWindow(args = {}) {
  const minimumDecodedCount = Math.max(1, Math.floor(Number(args.minimumDecodedCount) || 1));
  const galleryScroll = document.querySelector(args.galleryScrollSelector);
  const emptyState = {
    candidateCount: 0,
    visibleCardKeys: [],
    visibleCardOccurrenceKeys: [],
    decodedCards: [],
    schedulerSettled: false,
    terminalCount: 0,
  };
  if (!(galleryScroll instanceof HTMLElement)) return args.snapshot ? emptyState : false;
  const galleryBounds = galleryScroll.getBoundingClientRect();
  if (!(galleryBounds.width > 0 && galleryBounds.height > 0)) return args.snapshot ? emptyState : false;
  const diagnostics = globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__;
  const schedulerSettled = Boolean(
    diagnostics
    && diagnostics.active === 0
    && diagnostics.queuedVisible === 0
    && diagnostics.queuedNear === 0
    && diagnostics.queuedBackground === 0
  );
  const entries = [...document.querySelectorAll(args.cardSelector)].map((card) => {
    const cardBounds = card.getBoundingClientRect();
    const intersects = cardBounds.width > 0
      && cardBounds.height > 0
      && cardBounds.right > galleryBounds.left
      && cardBounds.left < galleryBounds.right
      && cardBounds.bottom > galleryBounds.top
      && cardBounds.top < galleryBounds.bottom;
    const image = card.querySelector(args.coverImageSelector);
    const key = String(card.getAttribute('data-gallery-card-key') || '').trim();
    const sectionKey = String(card.closest?.('[data-virtual-section-key]')
      ?.getAttribute('data-virtual-section-key') || '').trim();
    const productionSrc = image instanceof HTMLImageElement
      ? String(image.getAttribute('data-production-cover-src') || '').trim()
      : '';
    const artboxState = String(
      card.querySelector('[data-album-artbox-state]')
        ?.getAttribute('data-album-artbox-state') || '',
    ).trim().toLowerCase();
    let album = {};
    try {
      album = JSON.parse(String(
        card.querySelector('[data-open-tracklist="1"][data-album]')?.getAttribute('data-album') || '{}',
      ));
    } catch (_error) {
      album = {};
    }
    const expectedCover = Boolean(
      productionSrc
      || String(album?.cover_ref || '').trim()
      || String(album?.remote_cover_thumbnail_url || album?.remote_cover_url || '').trim()
    );
    return {
      key,
      occurrenceKey: sectionKey && key ? `${sectionKey}\u0000${key}` : '',
      productionSrc,
      expectedCover,
      intentionalNoCover: !expectedCover
        && !(image instanceof HTMLImageElement)
        && artboxState === 'empty',
      intersects,
      decoded: image instanceof HTMLImageElement && image.complete && image.naturalWidth > 0,
      terminal: intersects
        && image instanceof HTMLImageElement
        && image.complete
        && image.naturalWidth < 1
        && schedulerSettled,
    };
  }).filter((entry) => entry.key && entry.intersects);
  const visibleCardKeys = entries.map(({ key }) => key);
  const expectedCoverEntries = entries.filter((entry) => entry.expectedCover);
  const coveredEntries = expectedCoverEntries.filter((entry) => entry.productionSrc);
  const windowState = {
    visibleCardKeys,
    visibleCardOccurrenceKeys: entries.map(({ occurrenceKey }) => occurrenceKey).filter(Boolean),
    candidateCount: expectedCoverEntries.length,
    decodedCards: coveredEntries.filter((entry) => entry.decoded).map(({ key, productionSrc }) => ({
      key,
      productionSrc,
    })),
    schedulerSettled,
    terminalCount: coveredEntries.filter((entry) => entry.terminal).length,
  };
  if (args.snapshot) return windowState;
  if (windowState.candidateCount === 0) {
    return Boolean(
      args.allowIntentionalNoCoverWindow
      && entries.length > 0
      && entries.every((entry) => entry.intentionalNoCover)
    );
  }
  return coveredEntries.length === expectedCoverEntries.length
    && (args.requireEveryExpectedCoverDecoded
      ? windowState.decodedCards.length === windowState.candidateCount
      : windowState.decodedCards.length >= minimumDecodedCount
        && windowState.decodedCards.length + windowState.terminalCount === windowState.candidateCount);
}

// With `sources`, it lists every visible decoded cover's URL and the page time of the read instead, for
// diagnostics read right after a measurement.
function hasFirstDecodedVisibleGalleryCover(args = {}) {
  const galleryScroll = document.querySelector(args.galleryScrollSelector);
  if (!(galleryScroll instanceof HTMLElement)) return args.sources ? { readAt: performance.now(), sources: [] } : false;
  const galleryBounds = galleryScroll.getBoundingClientRect();
  const isVisibleDecoded = (card) => {
    const bounds = card.getBoundingClientRect();
    const image = card.querySelector(args.coverImageSelector);
    return image instanceof HTMLImageElement
      && image.complete
      && image.naturalWidth > 0
      && bounds.width > 0
      && bounds.height > 0
      && bounds.right > galleryBounds.left
      && bounds.left < galleryBounds.right
      && bounds.bottom > galleryBounds.top
      && bounds.top < galleryBounds.bottom;
  };
  const cards = [...document.querySelectorAll(args.cardSelector)];
  if (!args.sources) return cards.some(isVisibleDecoded);
  return {
    readAt: performance.now(),
    sources: cards.filter(isVisibleDecoded).map((card) => card.querySelector(args.coverImageSelector).currentSrc),
  };
}

export { hasFirstDecodedVisibleGalleryCover, readDecodedProductionCardWindow };

export class GalleryPage extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.albumCard = new AlbumCard(page, testInfo);
    this.albumCards = this.albumCard.cards;
    this.albumDetailsButtons = this.albumCard.detailsButtons;
    this.libraryLoader = page.locator(this.libraryLoaderSelector);
    this.libraryLoaderSpinner = page.locator(this.libraryLoaderSpinnerSelector);
    this.libraryLoaderStatus = page.locator(this.libraryLoaderStatusSelector);
    this.libraryLoaderTitle = page.locator(this.libraryLoaderTitleSelector);
    this.artistHeadings = page.locator(this.artistHeadingSelector);
    this.artistSections = page.locator(this.artistSectionSelector);
    this.albumOpenTriggers = page.locator('#albums-scroll .album-card .album-open-trigger');
    this.sectionLabels = page.locator(this.sectionLabelSelector);
    this.emptyFamilySelection = page.locator('[data-gallery-empty-selection]');
    // The device copy (instant return): its marker says whether the page came from the server or the
    // copy, and the notice shows while the copy is read-only.
    this.appCopyMarker = page.locator('meta[name="album-haven-app-copy"]');
    this.appCopyOfflineNotice = page.locator('#app-copy-offline-notice');
    // Its full line (the desktop's) and short line (the phone's), worded "Offline" for the device
    // offline and "Server unavailable" for a server an online device cannot reach (owner, 2026-12-06).
    this.appCopyNoticeFullText = this.appCopyOfflineNotice.locator('.app-bar-offline__full .offline-notice__text');
    this.appCopyNoticeShortText = this.appCopyOfflineNotice.locator('.app-bar-offline__short .offline-notice__text');
    // A view the server could not be reached for: its OfflineNotice in place of the albums, and the
    // line ending a kept gallery that cannot load more.
    this.unreachable = page.locator('[data-gallery-unreachable] [data-offline-notice]');
    // v004: the centered message's "Offline" or "Server unavailable" title (with the small cloud) and
    // its detail line.
    this.unreachableTitle = this.unreachable.locator('.offline-notice__title');
    this.unreachableDetail = this.unreachable.locator('.offline-notice__text');
    this.galleryEndOffline = page.locator('#gallery-end-offline');
    this.galleryContext = page.locator('[data-gallery-bar-instance="gallery"] .gallery-bar__context');
    this.galleryContextName = this.galleryContext.locator('[data-gallery-context-name]');
    this.galleryContextMetadata = this.galleryContext.locator('[data-gallery-context-metadata]');
    this.galleryContextInlineTotal = this.galleryContext.locator('[data-gallery-context-inline-total]');
    // The header holds a desktop and a phone summary; CSS shows one per layout.
    this.galleryContextCountryPills = this.galleryContext.locator('.ui-metadata-pill--country:visible');
    this.galleryContextGenrePills = this.galleryContext.locator('.ui-metadata-pill--genre:visible');
    this.galleryContextSummary = page.locator('[data-gallery-context-summary]');
    // The two-line artist header's second line: "N albums • genre" (the album count left the title line).
    this.galleryContextSummaryCount = this.galleryContext.locator('[data-gallery-context-summary] .gallery-bar__summary-count:visible');
    // Owner (2026-12-01): the genres group draws the one fat dot before its first shown genre.
    this.galleryContextSummaryDivider = this.galleryContext.locator('[data-gallery-context-summary] .gallery-bar__artist-genres:visible');
    this.artistInfoTrigger = this.galleryContext.locator('[data-artist-info-trigger]');
    this.phoneHome = page.locator('#mobile-home');
    this.pageMarkedWithWindow = page.locator('body.modal-open');
    this.phoneAlbumPage = page.locator('#mobile-page-outlet #track-modal');
    this.phoneBack = page.locator('#mobile-back-button');
    this.artistInfoPanel = page.locator('[data-artist-info-overlay]');
    this.artistInfoHeading = this.artistInfoPanel.locator('h2');
    this.artistInfoBody = this.artistInfoPanel.locator('.artist-info-overlay__body');
    this.firstArtistHeadingInfoTrigger = page.locator('.family-artist-header [data-artist-info-trigger]').first();
    this.artistInfoTaggedAsLines = this.artistInfoPanel.getByText(/Tagged as/);
    this.artistInfoCountryPills = this.artistInfoPanel.locator('.ui-metadata-pill--country');
    this.artistInfoGenrePills = this.artistInfoPanel.locator('.ui-metadata-pill--genre');
    this.artistInfoIdentities = this.artistInfoPanel.locator('[data-artist-info-identities]');
    this.artistInfoIdentityRows = this.artistInfoIdentities.locator('li');
    this.artistInfoLinks = this.artistInfoPanel.locator('a[href]');
    this.gallerySurface = page.locator('.shell-main-surface:has(> [data-gallery-bar-instance="gallery"])');
    this.galleryScroll = page.locator(this.galleryScrollSelector);
    this.allArtistsActiveLink = page.locator(this.allArtistsActiveSelector);
    this.sidebarArtists = page.locator(this.sidebarArtistSelector);
    this.coverReadyStates = page.locator(this.coverReadyStateSelector);
    this.galleryOptionsButton = page.locator('[data-gallery-bar-action="album-types"]');
    this.lastCardInFirstAlbumRow = page.locator('#albums-viewport .album-row')
      .first()
      .locator(this.albumCardWithinSectionSelector)
      .last();
    this.productionViewObserver = getProductionViewObserver(page);
  }

  async hasVisibleAlbum(albumName) {
    const album = this.albumCard.cardByAlbumName(albumName).first();
    if (await album.count() === 0) return false;
    return album.isVisible();
  }

  // Whether the Offline notice is in the document shown right now. Unlike the locator and
  // page.evaluate, Chrome's own evaluation never waits for a navigation still being held to commit.
  async readAppCopyOfflineNoticePresentNow() {
    const session = await this.page.context().newCDPSession(this.page);
    try {
      // parity-check: allow-read-only-measurement-evaluate -- reads whether the notice is in the current document
      const { result } = await session.send('Runtime.evaluate', {
        expression: "document.getElementById('app-copy-offline-notice') !== null",
        returnByValue: true,
      });
      return result.value;
    } finally {
      await session.detach();
    }
  }

  async readAlbumCardKeyAt(index) {
    // parity-check: allow-read-only-measurement-evaluate -- the identity of the card that holds one details button
    return this.albumDetailsButtons.nth(index).evaluate(button => button.closest('[data-gallery-card-key]').getAttribute('data-gallery-card-key'));
  }

  // Where the keyboard focus is: in which window, in the player, in the gallery or elsewhere; whether on the window's own
  // body or on a control of it, whether anything is drawn around it, how far what has the focus is scrolled.
  async readKeyboardFocus() {
    // parity-check: allow-read-only-measurement-evaluate -- which element has the focus, its outline and its scroll place
    return this.page.evaluate(() => {
      const node = document.activeElement;
      const overlay = node?.closest('#track-modal, #utility-modal, #tag-editor-modal, #tag-edit-confirm-modal, #cover-lookup-modal, #image-lightbox, #non-album-modal');
      const style = node ? getComputedStyle(node) : null;
      return {
        area: overlay?.id || (node?.closest('.global-player') ? 'player' : node?.closest('#albums-scroll') ? 'gallery' : 'elsewhere'),
        onWindow: Boolean(overlay) && node.tabIndex < 0,
        // The element itself, without its text: what a press outside the round is told by.
        element: node ? `${node.localName}${node.id ? `#${node.id}` : ''}${[...node.classList].map(name => `.${name}`).join('')}` : 'none',
        outline: style && style.outlineStyle !== 'none' ? style.outline : 'none',
        card: node?.closest('[data-gallery-card-key]')?.getAttribute('data-gallery-card-key') || '',
        scrolled: node ? node.scrollTop : 0,
        scrollable: node ? node.scrollHeight - node.clientHeight : 0,
      };
    });
  }

  // The gallery's place, the width its grid has, the width of its scroll bar's room, the first drawn card's box; whether
  // the overlay covers the gallery's scroll bar; and a point of the dark area beside the overlay's window, if it has one.
  async readGalleryBehind(overlay = null) {
    const over = overlay ? await overlay.elementHandle() : null;
    // parity-check: allow-read-only-measurement-evaluate -- the gallery's position and boxes, and what is painted over it
    const place = await this.galleryScroll.evaluate((gallery, cover) => {
      const box = gallery.getBoundingClientRect();
      const card = gallery.querySelector('[data-album-key]')?.getBoundingClientRect();
      const at = (x, y) => document.elementFromPoint(x, y);
      const middle = (box.top + box.bottom) / 2;
      const beside = cover && [[8, innerHeight / 2], [innerWidth - 8, innerHeight / 2], [innerWidth / 2, 8]]
        .find(([x, y]) => at(x, y) === cover);
      return {
        top: gallery.scrollTop,
        below: gallery.scrollHeight - gallery.clientHeight - gallery.scrollTop,
        width: gallery.clientWidth,
        bar: gallery.offsetWidth - gallery.clientWidth,
        card: card ? { left: card.left, width: card.width } : null,
        barCovered: !gallery.contains(at(box.right - 4, middle)),
        middle: { x: (box.left + box.right) / 2, y: middle },
        barPoint: { x: box.right - 4, y: middle },
        beside: beside ? { x: beside[0], y: beside[1] } : null,
      };
    }, over);
    await over?.dispose();
    return place;
  }

  async readScrollTop() {
    // parity-check: allow-read-only-measurement-evaluate -- read the production gallery scroll position
    return this.galleryScroll.evaluate((element) => element.scrollTop);
  }

  async readGalleryOptionsAppearance() {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the real gallery action's palette treatment
    return this.galleryOptionsButton.evaluate((button) => {
      const style = getComputedStyle(button);
      return {
        backgroundColor: style.backgroundColor,
        borderColor: style.borderColor,
        color: style.color,
      };
    });
  }

  get libraryLoaderSelector() {
    return '#library-loader';
  }

  get startupProgressSelector() {
    return '[data-startup-progress]';
  }

  get libraryLoaderSpinnerSelector() {
    return '#library-loader .library-loader-spinner';
  }

  get libraryLoaderStatusSelector() {
    return '#library-loader-status';
  }

  get libraryLoaderTitleSelector() {
    return '#library-loader-title';
  }

  get artistHeadingSelector() {
    return '#artist-groups .artist-name, [data-gallery-bar][data-gallery-context-kind="single-artist"] [data-gallery-context-name]';
  }

  get artistSectionSelector() {
    return '#artist-groups .artist-section';
  }

  get artistHeadingWithinSectionSelector() {
    return '.artist-name';
  }

  get albumCardWithinSectionSelector() {
    return '.album-card';
  }

  get albumRowWithinSectionSelector() {
    return '.album-row';
  }

  get albumTitleButtonWithinSectionSelector() {
    return '.album-title-button';
  }

  get albumDetailsButtonWithinSectionSelector() {
    return '[data-open-tracklist="1"]';
  }

  get sectionLabelSelector() {
    return '#artist-groups .section-split-label';
  }

  get galleryScrollSelector() {
    return '#albums-scroll';
  }

  /** The album drawn at the top of the gallery: its card key and how far its top is from the gallery's top. */
  async readGalleryTopAlbum() {
    // parity-check: allow-read-only-measurement-evaluate -- read which album card is drawn at the gallery's top edge
    return this.page.evaluate(() => {
      const scroller = document.getElementById('albums-scroll');
      const view = scroller.getBoundingClientRect();
      if (!view.width || !view.height) return { shown: false };
      const card = [...scroller.querySelectorAll('.album-card[data-gallery-card-key]')]
        .find(element => element.getBoundingClientRect().bottom >= view.top + 1);
      return { shown: true, scrollTop: scroller.scrollTop, key: card?.getAttribute('data-gallery-card-key') || '',
        offset: card ? Math.round(card.getBoundingClientRect().top - view.top) : null };
    });
  }

  /** Whether the album card `key` is drawn, and in the row at the gallery's top edge. */
  async readGalleryAlbumRow(key) {
    // parity-check: allow-read-only-measurement-evaluate -- read whether one album card is drawn in the gallery's top row
    return this.page.evaluate((wanted) => {
      const scroller = document.getElementById('albums-scroll');
      const view = scroller.getBoundingClientRect();
      const boxes = [...scroller.querySelectorAll('.album-card[data-gallery-card-key]')]
        .map(element => [element.getAttribute('data-gallery-card-key'), element.getBoundingClientRect()]);
      const first = boxes.find(([, box]) => box.bottom >= view.top + 1)?.[1];
      const card = boxes.find(([cardKey]) => cardKey === wanted)?.[1];
      return { drawn: Boolean(card), inTopRow: Boolean(card && first) && Math.abs(card.top - first.top) <= 2 };
    }, key);
  }

  /** What a painted frame shows of the gallery: its scroll place and the header naming the shown section. */
  get galleryPlacementProbes() {
    return {
      scroller: { selector: this.galleryScrollSelector, properties: ['scrollTop', 'clientHeight'] },
      context: { selector: '[data-gallery-bar-instance="gallery"] .gallery-bar__context', text: true },
    };
  }

  get allArtistsActiveSelector() {
    return '.artist-link.active[data-sidebar-all-artists="1"]';
  }

  get sidebarArtistSelector() {
    return '[data-sidebar-artist]';
  }

  sidebarArtistEntriesNamed(artist) {
    return this.page.locator(`${this.sidebarArtistSelector}[data-sidebar-artist=${JSON.stringify(artist)}]`);
  }

  get coverReadyStateSelector() {
    return '.cover img, .cover-placeholder';
  }

  sectionByArtistHeading(artistHeading) {
    return this.albumCard.sectionByArtistHeading(artistHeading);
  }

  // How far apart the vertical centers of an OfflineNotice line's cloud and its text's first line
  // are, in pixels (v004: one centerline for both).
  async readOfflineLineCenterOffset(notice) {
    // parity-check: allow-read-only-measurement-evaluate -- reads the rendered cloud and text boxes.
    return notice.evaluate((element) => {
      const cloud = element.querySelector('.offline-notice__cloud').getBoundingClientRect();
      const text = element.querySelector('.offline-notice__text');
      const lineHeight = parseFloat(getComputedStyle(text).lineHeight);
      const top = text.getBoundingClientRect().top;
      return Math.abs((cloud.top + cloud.height / 2) - (top + lineHeight / 2));
    });
  }

  get ownStylesheetSelector() {
    return 'link[rel="stylesheet"][href^="/static/"]';
  }

  // The page's own stylesheets that did not load (no rules), Settings' and Account's included.
  async readUnloadedStylesheets() {
    // parity-check: allow-read-only-measurement-evaluate -- reads which page stylesheets have rules.
    return this.page.evaluate(selector => [...document.querySelectorAll(selector)]
      // Same-origin sheets, so reading their rules never throws.
      .filter(link => !link.sheet || link.sheet.cssRules.length === 0)
      .map(link => link.getAttribute('href')), this.ownStylesheetSelector);
  }

  // Where the kept-library line's text ends and where the first album card visible in the gallery starts,
  // clipped to the gallery's scroll box: the line must never sit on top of content.
  async readOfflineNoticeClearance() {
    // parity-check: allow-read-only-measurement-evaluate -- reads the rendered line and card boxes.
    return this.page.evaluate(({ noticeSelector, cardSelector }) => {
      const notice = document.querySelector(`${noticeSelector} .offline-notice__text`).getBoundingClientRect();
      const scroll = document.getElementById('albums-scroll').getBoundingClientRect();
      const visibleTops = [...document.querySelectorAll(cardSelector)]
        .map(card => card.getBoundingClientRect())
        .filter(box => box.height > 0 && box.bottom > scroll.top && box.top < scroll.bottom)
        .map(box => Math.max(box.top, scroll.top));
      return { noticeBottom: notice.bottom, firstVisibleCardTop: Math.min(...visibleTops), partlyScrolled: visibleTops.some(top => top === scroll.top) };
    }, { noticeSelector: '#app-copy-offline-notice', cardSelector: this.albumCard.cardSelector });
  }

  // When the browser began receiving the page now on screen, in epoch ms: nothing that page shows,
  // such as the kept-library line, can have been on screen before it.
  async readDocumentReceivedAt() {
    // parity-check: allow-read-only-measurement-evaluate -- reads the navigation timing entry.
    return this.page.evaluate(() => performance.timeOrigin + performance.getEntriesByType('navigation')[0].responseStart);
  }

  headingByArtistName(artistName) {
    return this.artistHeadings.filter({ hasText: exactNormalizedText(artistName) }).first();
  }

  firstAlbumCardByArtistName(artistName) {
    return this.sectionByArtistHeading(artistName)
      .locator(this.albumCardWithinSectionSelector)
      .first();
  }

  albumRowsByArtistName(artistName) {
    return this.sectionByArtistHeading(artistName)
      .locator(this.albumRowWithinSectionSelector);
  }

  get familyArtistSections() {
    return this.page.locator('#artist-groups .artist-section.family');
  }

  familyArtistSectionByName(artistName) {
    return this.familyArtistSections.filter({
      has: this.page.locator('.artist-name').filter({ hasText: exactNormalizedText(artistName) }),
    });
  }

  // Records the open artist panel, the "i" it is open at and the gallery's bar as they were painted in each frame.
  async startArtistInfoFrames() {
    return startPaintedFrames(this.page, { trigger: '[data-artist-info-trigger][aria-expanded="true"]',
      panel: '[data-artist-info-overlay]', bar: '[data-gallery-bar-instance="gallery"]' });
  }

  // Where the open artist panel is, how far it and the gallery are scrolled, and at how many of five points of it
  // (four near its corners, one in its middle) something else is painted.
  async readArtistInfoPlace() {
    // parity-check: allow-read-only-measurement-evaluate -- read the open panel's boxes, scroll positions and what is painted over it
    return this.page.evaluate(() => {
      const box = (element) => {
        if (!element) return null;
        const { left, right, bottom, top } = element.getBoundingClientRect();
        return { left, right, bottom, top };
      };
      const panel = document.querySelector('[data-artist-info-overlay]');
      const body = panel.querySelector('.artist-info-overlay__body');
      const at = box(panel);
      const points = [[at.left + 20, at.top + 20], [at.right - 20, at.top + 20], [at.left + 20, at.bottom - 20],
        [at.right - 20, at.bottom - 20], [(at.left + at.right) / 2, (at.top + at.bottom) / 2]];
      return {
        panel: at,
        trigger: box(document.querySelector('[data-artist-info-trigger][aria-expanded="true"]')),
        bar: box(document.querySelector('[data-gallery-bar-instance="gallery"]')),
        window: { width: window.innerWidth, height: window.innerHeight },
        read: body.scrollTop,
        readable: body.scrollHeight - body.clientHeight,
        gallery: document.getElementById('albums-scroll').scrollTop,
        covered: points.filter(([x, y]) => !panel.contains(document.elementFromPoint(x, y))).length,
      };
    });
  }

  familyArtistInfoTrigger(artistName) {
    return this.page.locator('.family-artist-header')
      .getByRole('button', { name: `Information about ${artistName}`, exact: true })
      .first();
  }

  albumRowsByArtistAndAlbumName(artistName, albumName) {
    return this.albumRowsByArtistName(artistName).filter({
      has: this.page.locator(this.albumTitleButtonWithinSectionSelector).filter({
        hasText: exactNormalizedText(albumName),
      }),
    });
  }

  async readAlbumSubsectionTitle(artistName, albumName) {
    const row = this.albumRowsByArtistAndAlbumName(artistName, albumName).first();
    // parity-check: allow-read-only-measurement-evaluate -- atomically read the production subsection preceding one owned album row
    return row.evaluate((element) => {
      let sibling = element.previousElementSibling;
      while (sibling?.classList.contains('artist-rows-spacer')) sibling = sibling.previousElementSibling;
      return sibling?.querySelector('.artist-subsection-title')?.textContent?.trim() || null;
    });
  }

  async readArtistDiscographySections(artistName) {
    const section = this.sectionByArtistHeading(artistName);
    // parity-check: allow-read-only-measurement-evaluate -- read visible production headings and card labels in DOM order
    return section.evaluate((element, selectors) => {
      const sections = [{ title: null, albums: [] }];
      for (const block of element.querySelector('.artist-rows').children) {
        const heading = block.querySelector('.artist-subsection-title');
        if (heading) {
          sections.push({ title: heading.textContent.trim(), albums: [] });
        } else {
          for (const card of block.querySelectorAll(selectors.card)) {
            sections.at(-1).albums.push({
              name: card.querySelector(selectors.title).textContent.trim(),
              subtitle: card.querySelector(selectors.subtitle)?.textContent.trim() || '',
              key: card.getAttribute('data-gallery-card-key'),
            });
          }
        }
      }
      return sections;
    }, {
      card: this.albumCardWithinSectionSelector,
      title: this.albumTitleButtonWithinSectionSelector,
      subtitle: this.albumCard.subtitleWithinCardSelector,
    });
  }

  async readModeledAlbumDirection(artist, album, year = '') {
    // parity-check: allow-read-only-measurement-evaluate -- reads where the gallery's layout places one album row
    return this.page.evaluate(readModeledAlbumDirection, {
      artist, album, year, galleryScrollSelector: this.galleryScrollSelector,
    });
  }

  async readRenderedAlbumIdentities(artistName, expectedAlbumNames) {
    const section = this.sectionByArtistHeading(artistName);
    const matchingCards = section.locator(
      this.albumCardWithinSectionSelector,
    ).filter({
      has: this.page.locator(
        this.albumTitleButtonWithinSectionSelector,
      ),
    });
    // parity-check: allow-read-only-measurement-evaluate -- atomically read the current rendered production-card window without inspecting virtual-grid state
    return matchingCards.evaluateAll((cards, selectors) => {
      const expectedAlbums = new Set(selectors.expectedAlbumNames);
      return cards.map((element) => ({
        album: String(
          element.querySelector(selectors.albumTitleSelector)?.textContent || '',
        ).trim(),
        key: String(element.getAttribute('data-gallery-card-key') || '').trim(),
        year: String(
          element.querySelector('.album-year')?.textContent ?? String(element.querySelector(selectors.albumYearSelector)?.textContent || '').match(new RegExp(selectors.albumYearPattern))?.[1] ?? '',
        ).trim(),
      })).filter(({ album }) => expectedAlbums.has(album));
    }, {
      expectedAlbumNames: expectedAlbumNames.map((album) => String(album || '').trim()),
      albumTitleSelector: this.albumTitleButtonWithinSectionSelector,
      albumYearSelector: this.albumCard.yearWithinCardSelector,
      albumYearPattern: VISIBLE_ALBUM_YEAR_PATTERN,
    });
  }

  async readArtistTreeReflowCheckpoint(reference = null) {
    // parity-check: allow-read-only-measurement-evaluate -- atomically measure the production virtual grid and its visible anchor
    return this.galleryScroll.evaluate((scroll, reference) => {
      const rows = Array.from(scroll.querySelectorAll('.album-row'));
      const viewport = scroll.getBoundingClientRect();
      const triggers = Array.from(scroll.querySelectorAll('[data-open-tracklist="1"][data-album-key]'));
      const triggerKind = (trigger) => trigger.matches('.album-card__artbox-trigger') ? 'artbox' : 'title';
      const trigger = reference
        ? triggers.find((candidate) => candidate.getAttribute('data-album-key') === reference.anchorKey
          && candidate.closest('.album-card[data-gallery-card-key]')?.getAttribute('data-gallery-card-key') === reference.anchorCardKey
          && triggerKind(candidate) === reference.anchorTrigger)
        : triggers.find((candidate) => candidate.getBoundingClientRect().bottom >= viewport.top + 1);
      const card = trigger?.closest('.album-card[data-gallery-card-key]');
      const bounds = trigger?.getBoundingClientRect();
      const cardBounds = card?.getBoundingClientRect();
      const visible = (rect) => Boolean(rect && rect.bottom > viewport.top && rect.top < viewport.bottom);
      const template = rows.map((row) => getComputedStyle(row).gridTemplateColumns)
        .find((value) => String(value || '').trim()) || '';
      return {
        anchorKey: String(trigger?.getAttribute('data-album-key') || ''),
        anchorCardKey: String(card?.getAttribute('data-gallery-card-key') || ''),
        anchorTrigger: trigger ? triggerKind(trigger) : '',
        anchorVisible: visible(bounds) && visible(cardBounds),
        anchorOffset: bounds ? bounds.top - viewport.top : null,
        columns: template.split(/\s+/u).filter(Boolean).length,
        query: String(typeof state !== 'undefined' ? state?.view?.query || '' : ''),
        selectedArtist: String(typeof state !== 'undefined' ? state?.view?.selected_artist || '' : ''),
        scrollTop: Number(scroll.scrollTop || 0),
        reflowDiagnostics: globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ || null,
        galleryWidth: scroll.clientWidth,
      };
    }, reference);
  }

  // Page-clock record of the reference anchor card and its artist header on every animation frame while the
  // artist tree's edge moves (owner 2026-12-07): card top and width, header top, all against the gallery top.
  async startArtistTreeReflowObservation(reference) {
    // parity-check: allow-read-only-measurement-evaluate -- sample the production gallery geometry on the page clock without touching application state
    return this.galleryScroll.evaluateHandle((scroll, reference) => {
      const samples = [];
      let frame = 0;
      let stopped = false;
      const read = () => {
        const viewport = scroll.getBoundingClientRect();
        const card = Array.from(scroll.querySelectorAll(`.album-card[data-gallery-card-key]`))
          .find((candidate) => candidate.getAttribute('data-gallery-card-key') === reference.anchorCardKey);
        const header = card?.closest('[data-virtual-section-key]')?.querySelector('.family-artist-header');
        const cardBounds = card?.getBoundingClientRect();
        return {
          transitioning: Boolean(document.getElementById('shell-navigation-rail')?.classList.contains('is-transitioning')),
          cardTop: cardBounds ? cardBounds.top - viewport.top : null,
          cardWidth: cardBounds ? cardBounds.width : null,
          headerTop: header ? header.getBoundingClientRect().top - viewport.top : null,
        };
      };
      const sample = () => {
        if (stopped) return;
        const value = read();
        if (value.transitioning) samples.push(value);
        frame = requestAnimationFrame(sample);
      };
      const start = read();
      frame = requestAnimationFrame(sample);
      return {
        start,
        stop() {
          stopped = true;
          cancelAnimationFrame(frame);
          return { start, samples, end: read() };
        },
      };
    }, reference);
  }

  async finishArtistTreeReflowObservation(observation) {
    // parity-check: allow-read-only-measurement-evaluate -- stop the page-clock geometry sampler and return its record
    const record = await observation.evaluate((handle) => handle.stop());
    await observation.dispose();
    return record;
  }

  async readRenderedAlbumCardTrackCounts(artistName) {
    const section = this.sectionByArtistHeading(artistName);
    const renderedCards = section.locator(this.albumCardWithinSectionSelector);
    // parity-check: allow-read-only-measurement-evaluate -- atomically read the mounted production-card count labels
    return renderedCards.evaluateAll((cards, selectors) => cards.map((card) => {
      const trackCountText = String(
        card.querySelector(selectors.trackCountSelector)?.textContent || '',
      ).trim();
      const trackCountMatch = trackCountText.match(/^(\d+)\s+tracks?$/i);
      return {
        album: String(
          card.querySelector(selectors.albumTitleSelector)?.textContent || '',
        ).trim(),
        year: String(
          card.querySelector('.album-year')?.textContent ?? String(card.querySelector(selectors.albumYearSelector)?.textContent || '').match(new RegExp(selectors.albumYearPattern))?.[1] ?? '',
        ).trim(),
        trackCount: trackCountMatch ? Number(trackCountMatch[1]) : -1,
        trackCountText,
      };
    }).filter(({ album }) => Boolean(album)), {
      albumTitleSelector: this.albumTitleButtonWithinSectionSelector,
      albumYearSelector: this.albumCard.yearWithinCardSelector,
      albumYearPattern: VISIBLE_ALBUM_YEAR_PATTERN,
      trackCountSelector: this.albumCard.trackCountWithinCardSelector,
    });
  }

  // Page-clock record of the named albums' card track counts, one entry per rendered change,
  // plus the moment the button named startButtonText is clicked.
  async startAlbumCardTrackCountObservation({ albums, startButtonText }) {
    // parity-check: allow-read-only-measurement-evaluate -- observe rendered card count labels on the page clock without touching application state
    const observation = await this.page.evaluateHandle((options) => {
      const names = new Set(options.albums);
      const changes = [];
      let startMs = null;
      let lastKey = '';
      let frame = 0;
      const read = () => {
        frame = 0;
        const counts = Object.fromEntries(options.albums.map((album) => [album, null]));
        document.querySelectorAll(options.cardSelector).forEach((card) => {
          const album = String(card.querySelector(options.titleSelector)?.textContent || '').trim();
          if (!names.has(album)) return;
          const match = String(card.querySelector(options.trackCountSelector)?.textContent || '')
            .trim().match(/^(\d+)\s+tracks?$/i);
          counts[album] = match ? Number(match[1]) : -1;
        });
        const key = JSON.stringify(counts);
        if (key === lastKey) return;
        lastKey = key;
        changes.push({ atMs: performance.now(), counts });
      };
      const schedule = () => { if (!frame) frame = requestAnimationFrame(read); };
      const onClick = (event) => {
        const button = event.target?.closest?.('button');
        if (startMs === null && String(button?.textContent || '').trim() === options.startButtonText) {
          startMs = performance.now();
        }
      };
      const observer = new MutationObserver(schedule);
      observer.observe(document.body, { childList: true, subtree: true, characterData: true });
      document.addEventListener('click', onClick, true);
      read();
      return {
        finish() {
          observer.disconnect();
          document.removeEventListener('click', onClick, true);
          if (frame) cancelAnimationFrame(frame);
          read();
          return { startMs, changes };
        },
      };
    }, {
      albums,
      startButtonText,
      cardSelector: `${this.artistSectionSelector} ${this.albumCardWithinSectionSelector}`,
      titleSelector: this.albumTitleButtonWithinSectionSelector,
      trackCountSelector: this.albumCard.trackCountWithinCardSelector,
    });
    let finished = null;
    return {
      async finish() {
        // parity-check: allow-read-only-measurement-evaluate -- stop the card count observer and return its page-clock record
        finished ??= observation.evaluate((owned) => owned.finish())
          .finally(() => observation.dispose());
        return finished;
      },
    };
  }

  // In-page timing (owner option 2, FTC-TAGS-015): page time from the next click to the first frame that shows
  // the expected artist's section in the gallery viewport with the expected card rendered in it. Read from the page's own clock, so the
  // test's probes and the trace's work never add to it.
  async startAlbumCardShownTiming({ artist, album }) {
    // parity-check: allow-read-only-measurement-evaluate -- observe the gallery for the first frame that shows the expected card
    const observation = await this.page.evaluateHandle((settings) => {
      let clickedAt = null;
      let shownAt = null;
      let scheduled = false;
      const scroll = () => document.querySelector(settings.galleryScrollSelector);
      const shows = () => {
        const viewport = scroll()?.getBoundingClientRect();
        if (!viewport) return false;
        const sections = [...document.querySelectorAll(settings.artistSectionSelector)];
        return sections.some((section) => {
          const heading = section.querySelector(settings.artistHeadingSelector);
          const contextName = sections.length === 1 && !heading
            ? document.querySelector(settings.singleArtistContextSelector)
              ?.querySelector('[data-gallery-context-name]')?.textContent
            : '';
          if (String(heading?.textContent || contextName || '').trim() !== settings.artist) return false;
          // The artist's section is on screen, and the card in it is rendered (the album may sit below the fold,
          // as the readiness check allows: FTC-TAGS-015's album is further down the Neal Morse gallery).
          const sectionBox = section.getBoundingClientRect();
          if (!(sectionBox.bottom > viewport.top && sectionBox.top < viewport.bottom)) return false;
          return [...section.querySelectorAll(settings.albumCardSelector)].some((card) => {
            if (String(card.querySelector(settings.albumTitleSelector)?.textContent || '').trim() !== settings.album) {
              return false;
            }
            const box = card.getBoundingClientRect();
            return box.width > 0 && box.height > 0 && getComputedStyle(card).visibility !== 'hidden';
          });
        });
      };
      // Checked once per frame after any change: the frame a change lands in is when it is first shown.
      const check = () => {
        if (scheduled || shownAt !== null || clickedAt === null) return;
        scheduled = true;
        requestAnimationFrame((frameTime) => {
          scheduled = false;
          if (shownAt === null && shows()) shownAt = frameTime;
        });
      };
      const observer = new MutationObserver(check);
      observer.observe(document.body, { childList: true, subtree: true, attributes: true, characterData: true });
      const onClick = (event) => {
        if (clickedAt !== null) return;
        clickedAt = event.timeStamp;
        check();
      };
      const onScroll = () => check();
      document.addEventListener('click', onClick, { capture: true });
      document.addEventListener('scroll', onScroll, { capture: true, passive: true });
      return {
        read: () => ({ clickedAt, shownAt }),
        finish() {
          observer.disconnect();
          document.removeEventListener('click', onClick, { capture: true });
          document.removeEventListener('scroll', onScroll, { capture: true });
          return { clickedAt, shownAt };
        },
      };
    }, {
      artist: String(artist || '').trim(),
      album: String(album || '').trim(),
      albumCardSelector: this.albumCardWithinSectionSelector,
      albumTitleSelector: this.albumTitleButtonWithinSectionSelector,
      artistHeadingSelector: this.artistHeadingWithinSectionSelector,
      artistSectionSelector: this.artistSectionSelector,
      galleryScrollSelector: this.galleryScrollSelector,
      singleArtistContextSelector: this.albumCard.singleArtistContextSelector,
    });
    return {
      async peek() {
        // parity-check: allow-read-only-measurement-evaluate -- read the card timing observer's page-clock record
        return observation.evaluate((owned) => owned.read());
      },
      async finish() {
        // parity-check: allow-read-only-measurement-evaluate -- stop the card timing observer and return its page-clock record
        try {
          return await observation.evaluate((owned) => owned.finish());
        } finally {
          await observation.dispose();
        }
      },
    };
  }

  get galleryAlbumCardSelector() {
    return '#artist-groups .album-card';
  }

  // FTC-LIVE-UPDATES-001: the wall-clock time (Date.now(), comparable with the test's) at which the gallery first
  // shows a card for every name in [shown] and none for any name in [hidden]; 0 until then.
  async startGalleryCardsSettledTiming({ shown, hidden }) {
    // parity-check: allow-read-only-measurement-evaluate -- observe the gallery for when its cards show and hide the named albums
    const observation = await this.page.evaluateHandle((settings) => {
      let settledAt = 0;
      const settled = () => {
        const titles = [...document.querySelectorAll(settings.cardSelector)].map((card) => card.textContent || '');
        return settings.shown.every((name) => titles.some((text) => text.includes(name)))
          && settings.hidden.every((name) => !titles.some((text) => text.includes(name)));
      };
      const observer = new MutationObserver(() => {
        if (!settledAt && settled()) {
          settledAt = Date.now();
          observer.disconnect();
        }
      });
      observer.observe(document.body, { childList: true, subtree: true, characterData: true });
      return {
        read: () => settledAt,
        stop() {
          observer.disconnect();
          return settledAt;
        },
      };
    }, { shown, hidden, cardSelector: this.galleryAlbumCardSelector });
    return {
      async settledAt() {
        // parity-check: allow-read-only-measurement-evaluate -- read the gallery observer's settled time
        return observation.evaluate((owned) => owned.read());
      },
      async stop() {
        // parity-check: allow-read-only-measurement-evaluate -- stop the gallery observer and return its settled time
        try {
          return await observation.evaluate((owned) => owned.stop());
        } finally {
          await observation.dispose();
        }
      },
    };
  }

  async readMountedAlbumInventory() {
    // parity-check: allow-read-only-measurement-evaluate -- atomically read every mounted production-card identity and row position across current gallery sections
    return this.page.locator(this.artistSectionSelector).evaluateAll((sections, selectors) => (
      sections.flatMap((section, sectionIndex) => {
        const heading = section.querySelector(selectors.artistHeadingSelector);
        const contextName = sections.length === 1 && !heading
          ? document.querySelector(selectors.singleArtistContextSelector)
            ?.querySelector('[data-gallery-context-name]')?.textContent
          : '';
        const groupArtist = String(heading?.textContent || contextName || '').trim();
        if (!groupArtist) throw new Error('Mounted album inventory requires an exact visible artist identity.');
        const sectionBounds = section.getBoundingClientRect();
        return [...section.querySelectorAll(selectors.albumCardSelector)].map(
          (card, orderIndex) => {
            const row = card.closest(selectors.albumRowSelector) || card;
            return {
              album: String(
                card.querySelector(selectors.albumTitleSelector)?.textContent || '',
              ).trim(),
              groupArtist,
              key: String(card.getAttribute('data-gallery-card-key') || '').trim(),
              orderIndex,
              rowTop: Math.round(row.getBoundingClientRect().top - sectionBounds.top),
              sectionIndex,
              trackCount: String(
                card.querySelector(selectors.trackCountSelector)?.textContent || '',
              ).trim(),
              year: String(
                card.querySelector('.album-year')?.textContent ?? String(card.querySelector(selectors.albumYearSelector)?.textContent || '').match(new RegExp(selectors.albumYearPattern))?.[1] ?? '',
              ).trim(),
            };
          },
        );
      })
    ), {
      albumCardSelector: this.albumCardWithinSectionSelector,
      albumRowSelector: this.albumRowWithinSectionSelector,
      albumTitleSelector: this.albumTitleButtonWithinSectionSelector,
      albumYearSelector: this.albumCard.yearWithinCardSelector,
      albumYearPattern: VISIBLE_ALBUM_YEAR_PATTERN,
      artistHeadingSelector: this.artistHeadingWithinSectionSelector,
      singleArtistContextSelector: this.albumCard.singleArtistContextSelector,
      trackCountSelector: this.albumCard.trackCountWithinCardSelector,
    });
  }

  async readProductionVisibleAlbumObservation(artistName, expectedAlbumNames) {
    const section = this.sectionByArtistHeading(artistName);
    // parity-check: allow-read-only-measurement-evaluate -- atomically read the visible production section count and expected album identities
    const observation = await section.evaluate((element, selectors) => {
      const sectionCount = element.querySelector('.family-artist-header > span:last-child, .artist-meta');
      const context = document.querySelector(selectors.singleArtistContextSelector);
      const ownsSingleArtist = !element.querySelector('.artist-name')
        && document.querySelectorAll(selectors.artistSectionSelector).length === 1
        && String(context?.querySelector('[data-gallery-context-name]')?.textContent || '').trim() === selectors.artistName;
      // A single-artist header puts the count on its second line ("N albums • genre"); the inline total
      // after the name is an older placement that stays hidden and empty in the two-line header.
      const singleArtistCount = ownsSingleArtist
        ? context.querySelector('[data-gallery-context-summary] .gallery-bar__summary-count')?.textContent
          || context.querySelector('[data-gallery-context-inline-total]')?.textContent
        : '';
      const artistMetaText = String(sectionCount?.textContent || singleArtistCount || '').trim();
      const expectedAlbums = new Set(selectors.expectedAlbumNames);
      const renderedIdentities = [...element.querySelectorAll(selectors.albumCardSelector)]
        .map((card) => ({
          album: String(
            card.querySelector(selectors.albumTitleSelector)?.textContent || '',
          ).trim(),
          year: String(
            card.querySelector('.album-year')?.textContent ?? String(card.querySelector(selectors.albumYearSelector)?.textContent || '').match(new RegExp(selectors.albumYearPattern))?.[1] ?? '',
          ).trim(),
        }))
        .filter(({ album }) => expectedAlbums.has(album));
      return {
        artistMetaText,
        renderedIdentities,
      };
    }, {
      albumCardSelector: this.albumCardWithinSectionSelector,
      albumTitleSelector: this.albumTitleButtonWithinSectionSelector,
      albumYearSelector: this.albumCard.yearWithinCardSelector,
      albumYearPattern: VISIBLE_ALBUM_YEAR_PATTERN,
      expectedAlbumNames: expectedAlbumNames.map((album) => String(album || '').trim()),
      artistName: String(artistName || '').trim(),
      artistSectionSelector: this.artistSectionSelector,
      singleArtistContextSelector: this.albumCard.singleArtistContextSelector,
    });
    return {
      albumCount: parseArtistAlbumCount(observation.artistMetaText),
      renderedIdentities: observation.renderedIdentities,
    };
  }


  readViewGenerationState(artistName = '') {
    const observation = this.productionViewObserver.read();
    const error = observation.latestFullPayloadError || observation.latestGalleryPageError;
    if (error) throw new Error(`Production view observation failed: ${error}`);
    if (artistName) {
      return {
        revision: Number(observation.topologyRevision || 0),
        activityRevision: Number(observation.stateRevision || 0),
        artistTopology: observation.galleryArtistTopologies?.[artistName] ?? null,
        settled: Number(observation.activeRequestCount || 0) === 0
          && Number(observation.pendingPayloadReadCount || 0) === 0,
      };
    }
    // parity-check: allow-read-only-measurement-evaluate -- correlate production request and render generations
    return this.page.evaluate(() => ({
      nowMs: performance.now(),
      query: new URL(location.href).searchParams.get('q') || '',
      renderGeneration: Number(
        globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__?.latestRender?.renderGeneration || 0,
      ),
    })).then((browserState) => ({
      ...browserState,
      requestGeneration: Number(observation.requestGeneration || 0),
      revision: Number(observation.stateRevision || 0),
      settled: Number(observation.activeRequestCount || 0) === 0
        && Number(observation.pendingPayloadReadCount || 0) === 0,
    }));
  }

  async startSearchFirstVisibleObservation(expectedQuery, options = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- records the first confirmed paint of each visible search card and samples of a pending search; reads only
    const observationHandle = await this.page.evaluateHandle((settings) => {
      const gallery = document.querySelector('#artist-groups');
      if (!(gallery instanceof HTMLElement)) {
        throw new Error('Search first-visible observation requires the mounted gallery.');
      }
      const normalize = (value) => String(value || '').replace(/\s+/gu, ' ').trim();
      const currentRenderGeneration = () => Number(
        globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__?.latestRender?.renderGeneration || 0,
      );
      let baselineRenderGeneration = currentRenderGeneration();
      let armed = false;
      let disposed = false;
      let framePending = false;
      let expectedKey = '';
      let expectedWaiter = null;
      let expectedTimer = 0;
      const confirmedPaints = new Map();

      const cardKey = (artist, album) => `${normalize(artist)}\u0000${normalize(album)}`;
      const queryMatches = () => (
        normalize(new URL(location.href).searchParams.get('q')) === settings.expectedQuery
      );
      const readVisibleCards = () => {
        const scrollRect = document.querySelector('#albums-scroll')?.getBoundingClientRect();
        if (!scrollRect || scrollRect.width <= 0 || scrollRect.height <= 0) return [];
        const sections = Array.from(gallery.querySelectorAll(settings.artistSectionSelector));
        const contextArtist = normalize(document.querySelector(settings.singleArtistContextSelector)
          ?.querySelector('[data-gallery-context-name]')?.textContent);
        return sections.flatMap((section) => {
          const artist = normalize(
            section.querySelector(settings.artistHeadingSelector)?.textContent,
          ) || (sections.length === 1 ? contextArtist : '');
          if (!artist) return [];
          return Array.from(section.querySelectorAll(settings.albumCardSelector)).flatMap((card) => {
            const album = normalize(card.querySelector(settings.albumTitleSelector)?.textContent);
            const rect = card.getBoundingClientRect();
            const style = getComputedStyle(card);
            const visible = Boolean(
              album
              && rect.width > 0
              && rect.height > 0
              && rect.right > 0
              && rect.bottom > 0
              && rect.left < innerWidth
              && rect.top < innerHeight
              && rect.right > scrollRect.left
              && rect.left < scrollRect.right
              && rect.bottom > scrollRect.top
              && rect.top < scrollRect.bottom
              && style.display !== 'none'
              && style.visibility !== 'hidden'
              && card.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })
            );
            return visible ? [{ album, artist, key: cardKey(artist, album) }] : [];
          });
        });
      };
      const finishExpected = () => {
        const timing = confirmedPaints.get(expectedKey);
        if (!timing || !expectedWaiter) return;
        clearTimeout(expectedTimer);
        observer.disconnect();
        expectedWaiter.resolve(timing);
        expectedWaiter = null;
      };
      let initialVisibleCardCount = 0;
      const pendingSearch = { samples: 0, visiblePreviousCards: 0, missingSearchLoader: 0 };
      const observePendingSearch = () => {
        if (!armed || disposed) return;
        const visibleCardCount = readVisibleCards().length;
        if (typeof state !== 'undefined' && state.ui?.pendingGallerySearch) {
          pendingSearch.samples += 1;
          pendingSearch.visiblePreviousCards += visibleCardCount;
          const loader = document.querySelector('#library-loader');
          if (!loader?.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })
              || !loader.classList.contains('is-searching')
              || document.querySelector('#library-loader-title')?.textContent !== 'Searching') {
            pendingSearch.missingSearchLoader += 1;
          }
        }
        requestAnimationFrame(observePendingSearch);
      };
      const schedulePaintConfirmation = () => {
        if (!armed || disposed || framePending) return;
        framePending = true;
        requestAnimationFrame(() => {
          framePending = false;
          if (
            disposed
            || !queryMatches()
            || currentRenderGeneration() <= baselineRenderGeneration
          ) return;
          const domReadyAtMs = performance.now();
          const candidates = readVisibleCards();
          requestAnimationFrame(() => {
            if (
              disposed
              || !queryMatches()
              || currentRenderGeneration() <= baselineRenderGeneration
            ) return;
            const paintedAtMs = performance.now();
            const view = typeof state === 'undefined' ? null : state.view;
            const result = {
              query: String(view?.query || '').trim(),
              payloadTier: String(view?.payload_tier || 'full'),
              partial: Boolean(view?.initial_view_partial),
              albumKeys: [...new Set(['artist_groups', 'primary_artist_groups', 'family_artist_groups']
                .flatMap(field => Array.isArray(view?.[field]) ? view[field] : [])
                .flatMap(group => group.albums || [])
                .map(album => String(album.key || '').trim()).filter(Boolean))].sort(),
            };
            const stillVisible = new Set(readVisibleCards().map((card) => card.key));
            for (const candidate of candidates) {
              if (!stillVisible.has(candidate.key) || confirmedPaints.has(candidate.key)) continue;
              confirmedPaints.set(candidate.key, {
                domReadyAtMs, paintedAtMs, result,
                initialVisibleCardCount,
                pendingSearch: { ...pendingSearch },
              });
            }
            finishExpected();
          });
        });
      };
      const observer = new MutationObserver(schedulePaintConfirmation);
      observer.observe(gallery, {
        attributes: true,
        childList: true,
        characterData: true,
        subtree: true,
      });

      return {
        arm() {
          observer.takeRecords();
          confirmedPaints.clear();
          baselineRenderGeneration = currentRenderGeneration();
          armed = true;
          initialVisibleCardCount = readVisibleCards().length;
          requestAnimationFrame(observePendingSearch);
          return performance.now();
        },
        dispose() {
          disposed = true;
          clearTimeout(expectedTimer);
          observer.disconnect();
        },
        readExpectedPaint(expected) {
          expectedKey = cardKey(expected.artist, expected.album);
          if (!expectedKey.replace('\u0000', '')) {
            throw new Error('Search first-visible observation requires an expected artist and album.');
          }
          const timing = confirmedPaints.get(expectedKey);
          if (timing) {
            observer.disconnect();
            return timing;
          }
          schedulePaintConfirmation();
          return new Promise((resolve, reject) => {
            expectedWaiter = { reject, resolve };
            expectedTimer = setTimeout(() => {
              observer.disconnect();
              expectedWaiter = null;
              reject(new Error(
                `Expected search card was not confirmed painted within ${settings.timeout} ms.`,
              ));
            }, settings.timeout);
          });
        },
      };
    }, {
      albumCardSelector: this.albumCardWithinSectionSelector,
      albumTitleSelector: this.albumCard.titleButtonSelector,
      artistHeadingSelector: this.artistHeadingWithinSectionSelector,
      artistSectionSelector: this.artistSectionSelector,
      expectedQuery: String(expectedQuery || '').trim(),
      singleArtistContextSelector: this.albumCard.singleArtistContextSelector,
      timeout: Number(options.timeout || 120000),
    });
    let disposed = false;
    return {
      // parity-check: allow-read-only-measurement-evaluate -- arm the browser-local search paint observer
      arm: () => observationHandle.evaluate((observation) => observation.arm()),
      // parity-check: allow-read-only-measurement-evaluate -- read the first browser-confirmed paint for the canonical complete-result card
      readExpectedPaint: (expectedCard) => observationHandle.evaluate(
        (observation, expected) => observation.readExpectedPaint(expected),
        expectedCard,
      ),
      dispose: async () => {
        if (disposed) return;
        disposed = true;
        // parity-check: allow-read-only-measurement-evaluate -- disconnect the browser-local measurement observer
        await observationHandle.evaluate((observation) => observation.dispose());
        await observationHandle.dispose();
      },
    };
  }

  async readVirtualGridDiagnostics() {
    // parity-check: allow-read-only-measurement-evaluate -- snapshot bounded production virtual-grid diagnostics
    return this.page.evaluate(() => {
      const diagnostics = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
      if (!diagnostics || typeof diagnostics !== 'object') return null;
      return JSON.parse(JSON.stringify(diagnostics));
    });
  }

  async readAlbumGalleryViewportState(artistName, albumName, options = {}) {
    const year = String(options.year || '').trim();
    const cards = year
      ? this.albumCard.cardByIdentity(artistName, albumName, year)
      : this.albumCard.cardsByArtistAndAlbum(artistName, albumName);
    const detailsAction = options.detailsAction === true;
    const titleSelector = options.exposure === true ? this.albumCard.titleButtonSelector : '';
    const targets = detailsAction ? cards.locator(this.albumCard.detailsButtonWithinCardSelector) : cards;
    // parity-check: allow-read-only-measurement-evaluate -- atomically measure the exact virtual card or intended details action against its gallery viewport
    return targets.evaluateAll(
      (cards, { galleryScrollSelector, detailsAction, titleSelector }) => {
        if (cards.length === 0) {
          return {
            attached: false,
            detached: true,
            intersects: false,
            offscreen: true,
            scrollDirection: 0,
          };
        }
        const galleryScroll = document.querySelector(galleryScrollSelector);
        if (!(galleryScroll instanceof HTMLElement)) {
          throw new Error('Expected the gallery scroll surface to be visible.');
        }
        const cardBounds = cards[0].getBoundingClientRect();
        const galleryBounds = galleryScroll.getBoundingClientRect();
        if (!(galleryBounds.width > 0 && galleryBounds.height > 0)) {
          throw new Error('Expected the gallery scroll surface to be visible.');
        }
        // The gallery geometry the card was measured against. The virtual grid moves its scroll position in a
        // later frame after a render (row measurement, then the reset to the top or the anchor restore), so a
        // scroll position read separately can belong to another layout than the card's direction.
        const gallery = {
          scrollTop: galleryScroll.scrollTop,
          maxScrollTop: Math.max(0, galleryScroll.scrollHeight - galleryScroll.clientHeight),
        };
        if (!(cardBounds.width > 0 && cardBounds.height > 0)) {
          return {
            attached: true,
            detached: false,
            intersects: false,
            offscreen: true,
            scrollDirection: 0,
            gallery,
          };
        }
        const intersects = detailsAction
          ? cardBounds.left >= galleryBounds.left && cardBounds.right <= galleryBounds.right
            && cardBounds.top >= galleryBounds.top && cardBounds.bottom <= galleryBounds.bottom
          : cardBounds.right > galleryBounds.left && cardBounds.left < galleryBounds.right
            && cardBounds.bottom > galleryBounds.top && cardBounds.top < galleryBounds.bottom;
        const scrollDirection = (detailsAction ? cardBounds.top < galleryBounds.top : cardBounds.bottom <= galleryBounds.top)
          ? -1
          : (detailsAction ? cardBounds.bottom > galleryBounds.bottom : cardBounds.top >= galleryBounds.bottom)
            ? 1
            : 0;
        // Unobscured (on request): the topmost element at the centre of the card's title belongs to the card.
        const title = titleSelector && !detailsAction && intersects ? cards[0].querySelector(titleSelector) : null;
        const titleBounds = title instanceof HTMLElement ? title.getBoundingClientRect() : null;
        const exposed = Boolean(intersects && titleBounds && titleBounds.width > 0 && titleBounds.height > 0
          && cards[0].contains(document.elementFromPoint(
            (titleBounds.left + titleBounds.right) / 2,
            (titleBounds.top + titleBounds.bottom) / 2,
          )));
        return {
          attached: true,
          detached: false,
          ...(titleSelector ? { exposed } : {}),
          intersects,
          offscreen: !intersects,
          scrollDirection,
          gallery,
        };
      },
      { galleryScrollSelector: this.galleryScrollSelector, detailsAction, titleSelector },
    );
  }

  async readAppliedGalleryProjection() {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the applied production projection and pure family-reuse diagnostic without fetching or mutating it
    return this.page.evaluate(readAppliedGalleryProjectionSnapshot);
  }

  async readAppliedAlbumTargetProjection(expected) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect only the queried production album target without transferring the complete gallery projection
    return this.page.evaluate(readAppliedGalleryProjectionSnapshot, expected);
  }

  async readStatusPayload() {
    const response = await authenticatedPageGet(this.page, '/status');
    if (!response.ok()) {
      throw new Error(`Expected production status telemetry, received HTTP ${response.status()}.`);
    }
    return response.json();
  }

  async readLatestProductionViewPayload() {
    const observation = await this.productionViewObserver.readLatestFullPayloadWhenSettled();
    if (observation.latestFullPayloadError) {
      throw new Error(`Production view observation failed: ${observation.latestFullPayloadError}`);
    }
    if (observation.latestFullPayload) return observation.latestFullPayload;
    const idle = observation.activeRequestCount === 0 && observation.pendingPayloadReadCount === 0;
    const location = observation.onlyRootContinuationsPending ? new URL(this.page.url()) : null;
    const rootContinuation = location && !['q', 'artist', 'playlist'].some(key => location.searchParams.get(key))
      && (!location.searchParams.get('surface') || location.searchParams.get('surface') === 'albums');
    if (idle && observation.bootstrapPresenceEligible === false && !rootContinuation) return null;
    if (idle || rootContinuation) {
      const bootstrap = await this.readProductionBootstrapPayload();
      const payload = bootstrap?.startup_payload?.first_paint_view || bootstrap?.initial_view;
      if (payload && ['full', 'gallery_page'].includes(String(payload.payload_tier || 'full'))
          && (idle || (payload.gallery_page && !payload.query && !payload.selected_artist))) {
        this.productionViewObserver.acceptBootstrapPresence(payload, observation.stateRevision);
        return payload;
      }
    }
    throw new Error('Expected an observed production view response or settled SSR payload before reading browse telemetry.');
  }

  async readAlbumTargetState(expected = {}, { fullProjection = false } = {}) {
    let initialObservation = this.productionViewObserver.read();
    if (initialObservation.latestFullPayloadError || initialObservation.latestGalleryPageError) {
      throw new Error(`Production view observation failed: ${initialObservation.latestFullPayloadError || initialObservation.latestGalleryPageError}`);
    }
    const initiallyBusy = initialObservation.activeRequestCount > 0
      || initialObservation.pendingPayloadReadCount > 0;
    let bootstrapPayload = initialObservation.bootstrapPresenceEligible !== false
      && !initialObservation.latestFullPayload && !initiallyBusy
      ? await this.readProductionBootstrapPayload()
      : null;
    if (bootstrapPayload) {
      const accepted = this.productionViewObserver.acceptBootstrapPresence(
        bootstrapPayload.startup_payload?.first_paint_view || bootstrapPayload.initial_view,
        initialObservation.stateRevision,
      );
      if (!accepted) bootstrapPayload = null;
      initialObservation = this.productionViewObserver.read();
    }
    const payload = initialObservation.latestFullPayload
      || bootstrapPayload?.startup_payload?.first_paint_view
      || bootstrapPayload?.initial_view
      || null;
    const expectedArtist = String(expected.artist || '').trim();
    const expectedAlbum = String(expected.album || '').trim();
    const canReadAppliedProjection = typeof this.page.evaluate === 'function'
      || Object.prototype.hasOwnProperty.call(this, 'readAppliedGalleryProjection');
    const readLocatorDomState = async () => {
      const [attachedMatch, loaderVisible, attachedArtists] = await Promise.all([
        this.albumCard.detailsButtonByArtistAndAlbum(expectedArtist, expectedAlbum).count().then(count => count > 0),
        this.libraryLoader.isVisible(),
        this.artistHeadings.allTextContents(),
      ]);
      let spinnerVisible = false;
      let loaderTitle = '';
      let loaderStatus = '';
      if (loaderVisible) {
        [spinnerVisible, loaderTitle, loaderStatus] = await Promise.all([
          this.libraryLoaderSpinner.isVisible(),
          this.libraryLoaderTitle.textContent().then(value => String(value || '').trim()),
          this.libraryLoaderStatus.textContent().then(value => String(value || '').trim()),
        ]);
      }
      return {
        attachedArtists: attachedArtists.map(artist => String(artist || '').trim()).filter(Boolean),
        attachedMatch,
        loaderStatus,
        loaderTitle,
        loaderVisible,
        spinnerVisible,
      };
    };
    const input = this.page.locator('#search-input');
    const inputQuery = await input.count() ? await input.inputValue() : '';
    const expectedQuery = expected.query === undefined
      ? String(inputQuery || '').trim()
      : String(expected.query || '').trim();
    const readAppliedProjection = () => (
      expectedQuery && !fullProjection && typeof this.page.evaluate === 'function'
        ? this.readAppliedAlbumTargetProjection({
          artist: expectedArtist,
          album: expectedAlbum,
          query: expectedQuery,
        })
        : this.readAppliedGalleryProjection()
    );
    const [projection, initialDom] = await Promise.all([
      canReadAppliedProjection ? readAppliedProjection() : Promise.resolve({
        ...(payload || {}),
        busy: false,
        pendingViewTransition: false,
        surface: 'albums',
        locationQuery: new URL(this.page.url()).searchParams.get('q') || '',
        locationArtist: new URL(this.page.url()).searchParams.get('artist') || '',
      }),
      readLocatorDomState(),
    ]);
    const targetLocation = new URL(this.page.url());
    const rootLocation = !['q', 'artist', 'playlist'].some(key => targetLocation.searchParams.get(key));
    const rootBootstrap = projection.gallery_page && rootLocation && !matchesAccumulatedRootProjection(payload, projection)
      ? await this.readProductionBootstrapPayload() : null;
    const canonicalEvidence = readAppliedAlbumTargetEvidence({
      ...initialObservation,
      latestFullPayload: payload,
    }, projection, rootLocation ? rootBootstrap?.startup_payload?.first_paint_view || rootBootstrap?.initial_view : null, {
      album: expectedAlbum,
      artist: expectedArtist,
    });
    const canonicalQuery = canonicalEvidence.canonicalQuery;
    const initialAttachedMatch = initialDom.attachedMatch;
    const locationQuery = new URL(this.page.url()).searchParams.get('q') || '';
    const { loaderStatus, loaderTitle, loaderVisible, spinnerVisible } = initialDom;
    const settledEmpty = loaderVisible
      && !spinnerVisible
      && loaderTitle === 'Nothing found'
      && loaderStatus === 'No artists, albums, or tracks matched your search.';
    const activeLoader = loaderVisible && !settledEmpty;
    const attachedArtists = initialDom.attachedArtists;
    const payloadObserved = payload !== null || initialObservation.galleryPayloadObserved === true
      || Boolean(initialObservation.latestCompletedSaveTaskPayload);
    const startupHydrating = !payloadObserved || Boolean(
      bootstrapPayload?.bootstrap?.startupHydration?.required,
    );
    const [finalProjection, finalDom] = await Promise.all([
      canReadAppliedProjection ? readAppliedProjection() : Promise.resolve(projection),
      readLocatorDomState(),
    ]);
    const finalAttachedMatch = finalDom.attachedMatch;
    const finalAttachedArtists = finalDom.attachedArtists;
    const finalObservation = this.productionViewObserver.read();
    if (finalObservation.latestFullPayloadError || finalObservation.latestGalleryPageError) {
      throw new Error(`Production view observation failed: ${finalObservation.latestFullPayloadError || finalObservation.latestGalleryPageError}`);
    }
    const observationChanged = finalObservation.stateRevision !== initialObservation.stateRevision
      || finalProjection.viewRevision !== projection.viewRevision
      || finalProjection.query !== projection.query
      || finalProjection.selected_artist !== projection.selected_artist;
    const domChanged = !hasStableDomEvidence(
      { attachedArtists, attachedMatch: initialAttachedMatch },
      { attachedArtists: finalAttachedArtists, attachedMatch: finalAttachedMatch },
    );
    const latestRequestLocation = URL.canParse(finalObservation.latestFullRequestUrl)
      ? new URL(finalObservation.latestFullRequestUrl)
      : null;
    const liveProjectionReady = Boolean(
      (initialObservation.pendingPayloadReadCount > 0 || finalObservation.pendingPayloadReadCount > 0)
      && canonicalEvidence.canonicalMatch && initialAttachedMatch && finalAttachedMatch
      && finalObservation.activeRequestCount === 0
      && !projection.busy && !projection.pendingViewTransition
      && !finalProjection.busy && !finalProjection.pendingViewTransition
      && !domChanged
      && String(finalProjection.query || '').trim() === expectedQuery
      && String(finalProjection.locationQuery || '').trim() === expectedQuery
      && String(finalProjection.locationArtist || '').trim()
        === String(targetLocation.searchParams.get('artist') || '').trim()
      && String(finalProjection.selected_artist || '').trim()
        === String(targetLocation.searchParams.get('artist') || '').trim()
      && latestRequestLocation
      && String(latestRequestLocation.searchParams.get('q') || '').trim() === expectedQuery
      && String(latestRequestLocation.searchParams.get('artist') || '').trim()
        === String(targetLocation.searchParams.get('artist') || '').trim()
      && String(latestRequestLocation.searchParams.get('surface') || 'albums')
        === String(targetLocation.searchParams.get('surface') || 'albums')
    );
    const pendingPayloadRead = initialObservation.pendingPayloadReadCount > 0
      || finalObservation.pendingPayloadReadCount > 0;
    const busy = (initialObservation.activeRequestCount > 0 && !liveProjectionReady)
      || projection.busy || projection.pendingViewTransition
      || finalProjection.busy || finalProjection.pendingViewTransition
      || finalObservation.activeRequestCount > 0
      || (pendingPayloadRead && !liveProjectionReady)
      || (observationChanged && !liveProjectionReady)
      || domChanged;
    // A target artist with no group at all (an excluded release's only owner) leaves no target
    // evidence; the complete response's own artists then prove which surface was applied.
    const surfaceArtists = canonicalEvidence.observedArtists.length || !canonicalEvidence.canonicalInventoryComplete
      ? canonicalEvidence.observedArtists
      : ['artist_groups', 'primary_artist_groups', 'family_artist_groups'].flatMap((field) => (
        (Array.isArray(payload?.[field]) ? payload[field] : [])
          .map((group) => String(group?.artist || group?.artist_display || '').trim())
      )).filter(Boolean);
    const canonicalApplied = canonicalEvidence.canonicalReadyMatch || liveProjectionReady || hasAppliedCanonicalArtistSurface(
      surfaceArtists,
      finalAttachedArtists,
      {
        loaderVisible,
        payloadPresent: payloadObserved,
        settledEmpty,
      },
    );

    return {
      activeLoader,
      activeRequestUrl: finalObservation.activeRequestUrl,
      attachedMatch: finalAttachedMatch,
      busy,
      canonicalApplied,
      canonicalInventoryComplete: canonicalEvidence.canonicalInventoryComplete,
      canonicalMatch: canonicalEvidence.canonicalMatch,
      canonicalReadyMatch: canonicalEvidence.canonicalReadyMatch || liveProjectionReady,
      canonicalSource: canonicalEvidence.canonicalSource,
      canonicalScopeComplete: initialObservation.canonicalScopeComplete === true
        && String(payload?.query || '').trim() === expectedQuery,
      canonicalQuery,
      expectedAlbum,
      expectedArtist,
      expectedQuery,
      inputQuery: String(inputQuery || '').trim(),
      latestFullRequestUrl: finalObservation.latestFullRequestUrl,
      loaderStatus,
      loaderTitle,
      locationQuery: String(locationQuery || '').trim(),
      observedAlbums: canonicalEvidence.observedAlbums,
      observedArtists: canonicalEvidence.observedArtists,
      pendingViewTransition: busy || (!startupHydrating && !canonicalApplied),
      settledEmpty,
      startupHydrating,
    };
  }

  async waitForCoverSchedulerIdle(options = {}) {
    await this.waitForPageCondition(() => {
      const diagnostics = globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__;
      return Boolean(
        diagnostics
        && diagnostics.active === 0
        && diagnostics.queuedVisible === 0
        && diagnostics.queuedNear === 0
        && diagnostics.queuedBackground === 0
      );
    }, { timeout: options.timeout || 30000 });
  }

  async waitForDecodedProductionCardWindow(options = {}) {
    const selectors = {
      cardSelector: this.albumCard.cardSelector,
      coverImageSelector: this.albumCard.coverImageWithinCardSelector,
      galleryScrollSelector: this.galleryScrollSelector,
      minimumDecodedCount: options.minimumDecodedCount,
      allowIntentionalNoCoverWindow: options.allowIntentionalNoCoverWindow === true,
      requireEveryExpectedCoverDecoded: options.requireEveryExpectedCoverDecoded === true,
    };
    try {
      await this.waitForPageCondition(
        readDecodedProductionCardWindow,
        { timeout: options.timeout || 10000 },
        selectors,
      );
    } catch (error) {
      // parity-check: allow-read-only-measurement-evaluate -- snapshot the stalled production-card window
      const windowState = await this.page.evaluate(readDecodedProductionCardWindow, {
        ...selectors,
        snapshot: true,
      });
      // parity-check: allow-read-only-measurement-evaluate -- explain a stalled virtual gallery window
      const diagnostics = await this.page.evaluate((args) => {
        const scroll = document.querySelector(args.galleryScrollSelector);
        const container = document.querySelector('#artist-groups');
        const topSpacer = document.querySelector('#albums-spacer-top');
        const bottomSpacer = document.querySelector('#albums-spacer-bottom');
        const rect = (element) => {
          if (!(element instanceof HTMLElement)) return null;
          const bounds = element.getBoundingClientRect();
          return {
            top: bounds.top,
            bottom: bounds.bottom,
            height: bounds.height,
          };
        };
        const scrollBounds = rect(scroll);
        return {
          scroll: scroll instanceof HTMLElement ? {
            scrollTop: scroll.scrollTop,
            clientHeight: scroll.clientHeight,
            scrollHeight: scroll.scrollHeight,
            bounds: scrollBounds,
          } : null,
          topSpacer: rect(topSpacer),
          bottomSpacer: rect(bottomSpacer),
          container: rect(container),
          sections: [...document.querySelectorAll('#artist-groups .artist-section')].map((section) => ({
            title: String(section.querySelector('.artist-name')?.textContent || '').trim(),
            bounds: rect(section),
          })),
          cards: [...document.querySelectorAll(args.cardSelector)].map((card) => {
            const image = card.querySelector(args.coverImageSelector);
            const bounds = rect(card);
            const productionSrc = image instanceof HTMLImageElement
              ? String(image.getAttribute('data-production-cover-src') || '').trim()
              : '';
            return {
              title: String(card.querySelector('.album-title-button')?.textContent || '').trim(),
              bounds,
              intersects: Boolean(bounds && scrollBounds
                && bounds.bottom > scrollBounds.top
                && bounds.top < scrollBounds.bottom),
              complete: image instanceof HTMLImageElement && image.complete,
              naturalWidth: image instanceof HTMLImageElement ? image.naturalWidth : 0,
              loading: image instanceof HTMLImageElement
                ? String(image.getAttribute('data-gallery-cover-loading') || '')
                : '',
              productionSrc,
              gallerySrc: image instanceof HTMLImageElement
                ? String(image.getAttribute('data-gallery-cover-src') || '').trim()
                : '',
              currentSrc: image instanceof HTMLImageElement ? image.currentSrc : '',
              imageHtml: image instanceof HTMLImageElement ? image.outerHTML : '',
              renderKey: String(card.getAttribute('data-gallery-card-render-key') || ''),
              sectionKey: String(card.closest?.('[data-virtual-section-key]')
                ?.getAttribute('data-virtual-section-key') || ''),
              cacheActive: productionSrc && typeof galleryCoverPreviewCache !== 'undefined'
                ? galleryCoverPreviewCache.hasActive(productionSrc)
                : null,
            };
          }),
          coverCache: { ...(globalThis.__ALBUM_HAVEN_GALLERY_COVER_CACHE__ || {}) },
          scheduler: { ...(globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__ || {}) },
          virtualGrid: { ...(globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ || {}) },
        };
      }, selectors);
      throw new Error(
        `Decoded production-card window stalled: ${JSON.stringify({ windowState, ...diagnostics })}`,
        { cause: error },
      );
    }

    // parity-check: allow-read-only-measurement-evaluate -- snapshot the settled production-card window
    return this.page.evaluate(readDecodedProductionCardWindow, {
      ...selectors,
      snapshot: true,
    });
  }

  firstDecodedVisibleCoverSelectors() {
    return {
      cardSelector: this.albumCard.cardSelector,
      coverImageSelector: this.albumCard.coverImageWithinCardSelector,
      galleryScrollSelector: this.galleryScrollSelector,
    };
  }

  // The gallery has applied a /view-data answer at least as new as this library revision (a save's
  // inventory_mutation_revision), so work started now is not overtaken by that save's refresh.
  async waitForAppliedInventoryRevision(revision, options = {}) {
    await this.waitForPageCondition((expected) => (
      typeof state !== 'undefined'
      && Number(state.ui?.appliedViewInventoryMutationRevision || 0) >= expected
    ), { timeout: options.timeout || 30000 }, Number(revision));
  }

  // Every animation frame from now on, whether the gallery scroll surface is on screen and where it is
  // scrolled; only changes are kept. stop() returns them, the first being the state when sampling started.
  async startScrollSurfaceFrames() {
    // parity-check: allow-read-only-measurement-evaluate -- sample the gallery scroll surface per animation frame
    const observation = await this.page.evaluateHandle((selector) => {
      const startedAt = performance.now();
      const frames = [];
      let running = true;
      const read = () => {
        const scroll = document.querySelector(selector);
        const box = scroll instanceof HTMLElement ? scroll.getBoundingClientRect() : null;
        return {
          shown: Boolean(box && !scroll.hidden && box.width > 0 && box.height > 0),
          top: scroll instanceof HTMLElement ? Math.round(scroll.scrollTop) : null,
        };
      };
      const sample = () => {
        if (!running) return;
        const frame = read();
        const last = frames.at(-1);
        if (!last || last.shown !== frame.shown || last.top !== frame.top) {
          frames.push({ at: Math.round(performance.now() - startedAt), ...frame });
        }
        requestAnimationFrame(sample);
      };
      sample();
      return { finish() { running = false; return frames; } };
    }, this.galleryScrollSelector);
    return {
      // parity-check: allow-read-only-measurement-evaluate -- stop the sampler and read its frames
      stop: () => observation.evaluate((sampler) => sampler.finish()),
    };
  }

  async waitForFirstDecodedVisibleCover(options = {}) {
    await this.waitForPageCondition(hasFirstDecodedVisibleGalleryCover, {
      timeout: options.timeout || 10000,
    }, this.firstDecodedVisibleCoverSelectors());
  }

  // The visible decoded covers' URLs, read with the same visibility rule as the wait above.
  async readDecodedVisibleCovers() {
    // parity-check: allow-read-only-measurement-evaluate -- lists the covers the first-decoded wait accepts
    return this.page.evaluate(hasFirstDecodedVisibleGalleryCover, {
      ...this.firstDecodedVisibleCoverSelectors(),
      sources: true,
    });
  }

  // The browser's own record of when it painted the first of `sources` (gallery covers carry elementtiming), in ms
  // after navigation start: { url, renderTime } or null.
  async readFirstGalleryCoverPaint(sources) {
    // parity-check: allow-read-only-measurement-evaluate -- reads the browser's buffered element paint timings
    return this.page.evaluate((coverSources) => new Promise((resolve) => {
      if (!PerformanceObserver.supportedEntryTypes?.includes('element')) {
        resolve(null);
        return;
      }
      const entries = [];
      const observer = new PerformanceObserver((list) => entries.push(...list.getEntries()));
      observer.observe({ type: 'element', buffered: true });
      setTimeout(() => {
        entries.push(...observer.takeRecords());
        observer.disconnect();
        const [first] = entries
          .filter((entry) => entry.identifier === 'gallery-cover' && entry.renderTime > 0
            && coverSources.includes(entry.url))
          .sort((left, right) => left.renderTime - right.renderTime);
        resolve(first ? { url: new URL(first.url).pathname, renderTime: Math.round(first.renderTime) } : null);
      }, 50);
    }), sources);
  }

  async waitForRootGalleryBoundaryProgress(previous, options = {}) {
    const now = Date.now();
    const timeout = Math.min(5000, (options.deadline ?? now + 5000) - now);
    if (timeout <= 0) throw new Error('Root gallery boundary exceeded its original deadline.');
    await this.waitForPageCondition(({ galleryScrollSelector, previousMaxScrollTop, cursor, revision }) => {
      const gallery = document.querySelector(galleryScrollSelector);
      const page = state.view?.gallery_page;
      return Boolean(gallery) && (
        Math.max(0, gallery.scrollHeight - gallery.clientHeight) > previousMaxScrollTop + 2
        || !page?.has_more
        || String(page.next_cursor || '') !== cursor
        || String(page.revision || '') !== revision
      );
    }, { timeout }, {
      galleryScrollSelector: this.galleryScrollSelector,
      previousMaxScrollTop: previous.maxScrollTop,
      cursor: previous.pageCursor,
      revision: previous.pageRevision,
    });
  }

  async waitForVirtualGalleryOwnership(options = {}) {
    // The server-rendered startup preview carries no section identities, and the
    // virtual grid defers its startup hydration while the gallery scrolls.
    await this.waitForPageCondition((selectors) => (
      Boolean(document.querySelector(selectors.virtualSectionSelector))
      && Array.from(document.querySelectorAll(selectors.sectionHeadingSelector))
        .every((heading) => heading.closest('[data-virtual-section-key]'))
      && !(typeof virtualGrid !== 'undefined' && virtualGrid?.hasDeferredMountedGroupUpdate?.())
    ), {
      timeout: options.timeout || 30000,
    }, {
      virtualSectionSelector: '#artist-groups [data-virtual-section-key]',
      sectionHeadingSelector: '#artist-groups .artist-name',
    });
  }

  // Wheels up until the app has requested the previous gallery page. Only one wheel is ever outstanding: the next
  // is sent only after the last one's scroll has settled without starting that request, so no wheel can land after
  // it and move the album its response must keep in place (FTC-GALLERY-NAV-031).
  async wheelUpUntilPreviousPageRequested({ maxWheels = 40, timeout = 10000 } = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- watch native wheel scrolls without changing the page
    const watch = await this.page.evaluateHandle(watchPreviousPageWheels, { galleryScrollSelector: this.galleryScrollSelector });
    const readOutcome = async () => {
      const outcome = await this.page.waitForFunction(
        readPreviousPageWheelOutcome, { galleryScrollSelector: this.galleryScrollSelector, watch }, { timeout },
      );
      try { return await outcome.jsonValue(); } finally { await outcome.dispose(); }
    };
    for (let wheels = 0; await readOutcome() !== 'requested'; wheels += 1) {
      if (wheels === maxWheels) throw new Error(`No previous gallery page was requested after ${maxWheels} settled wheels.`);
      const box = await this.galleryScroll.boundingBox();
      await this.page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      const distance = Math.max(500, Math.floor(box.height * 1.5));
      // parity-check: allow-read-only-measurement-evaluate -- name the position the next native wheel must reach
      await watch.evaluate((current, delta) => current.expectWheel(delta), distance);
      await this.page.mouse.wheel(0, -distance);
    }
    // parity-check: allow-read-only-measurement-evaluate -- remove the passive scroll listener
    await watch.evaluate(current => current.stop());
    await watch.dispose();
  }

  async waitForGalleryScrollMovement(previousScrollTop, direction, options = {}) {
    const deadline = options.deadline ?? Date.now() + (options.timeout || 5000);
    let previousMaxScrollTop = options.previousMaxScrollTop;
    const allowExtentExpansion = typeof options.onExtentExpanded === 'function';
    const detectsSupersedingRender = Number.isFinite(options.priorRenderGeneration);
    let priorRenderGeneration = options.priorRenderGeneration;
    while (true) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) throw new Error('Gallery scroll movement exceeded its original deadline.');
      const settleArgs = {
        expectedDirection: Number(direction || 1),
        galleryScrollSelector: this.galleryScrollSelector,
        priorPosition: Number(previousScrollTop || 0),
        targetScrollTop: options.targetScrollTop,
        previousMaxScrollTop,
        allowExtentExpansion,
        priorRenderGeneration: detectsSupersedingRender ? priorRenderGeneration : undefined,
      };
      try {
        if (detectsSupersedingRender) {
          // The settled-or-superseded outcome is read from the waited predicate's own value.
          const outcome = await this.page.waitForFunction(hasSettledVirtualGalleryRender, settleArgs, { timeout: remaining });
          const value = await outcome.jsonValue();
          await outcome.dispose();
          if (value === 'superseded') return 'superseded';
        } else {
          await this.waitForPageCondition(hasSettledVirtualGalleryRender, { timeout: remaining }, settleArgs);
        }
      } catch (error) {
        if (error?.name !== 'TimeoutError') throw error;
        // FTC-GALLERY-NAV-036 diagnosis: name what moved the gallery, or what kept it from settling.
        error.message += ` Gallery from scrollTop ${previousScrollTop}: ${JSON.stringify(await this.readGalleryScrollMovementDiagnostics())}`;
        throw error;
      }
      if (!allowExtentExpansion) return;
      // parity-check: allow-read-only-measurement-evaluate -- inspect committed extent; native input is the only scroll mutation.
      const geometry = await this.galleryScroll.evaluate(element => ({
        scrollTop: element.scrollTop,
        maxScrollTop: Math.max(0, element.scrollHeight - element.clientHeight),
        renderGeneration: globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__?.latestRender?.renderGeneration ?? null,
      }));
      if (Number(direction || 1) <= 0
        || Math.abs(geometry.scrollTop - previousScrollTop) > 1
        || geometry.maxScrollTop <= previousMaxScrollTop + 2
        || geometry.scrollTop >= geometry.maxScrollTop - 2) return;
      previousMaxScrollTop = geometry.maxScrollTop;
      // The committed extent growth is this traversal's own render: the next wheel is measured against it.
      if (detectsSupersedingRender && Number.isFinite(geometry.renderGeneration)) {
        priorRenderGeneration = geometry.renderGeneration;
      }
      if (Date.now() >= deadline) throw new Error('Gallery scroll movement exceeded its original deadline.');
      await options.onExtentExpanded();
    }
  }

  // The gallery's geometry, its root page state and the virtual grid's latest diagnostic events.
  async readGalleryScrollMovementDiagnostics() {
    // parity-check: allow-read-only-measurement-evaluate -- read the gallery geometry and the grid's own diagnostic log
    return this.page.evaluate((selector) => {
      const gallery = document.querySelector(selector);
      const grid = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
      const event = (entry) => entry && {
        type: entry.type,
        sequence: entry.sequence,
        epoch: Math.round(Number(entry.epoch || 0)),
        renderGeneration: entry.renderGeneration,
        scrollTop: entry.scrollTop,
        viewportTop: entry.viewportTop,
      };
      return {
        scrollTop: gallery?.scrollTop,
        scrollHeight: gallery?.scrollHeight,
        clientHeight: gallery?.clientHeight,
        now: Math.round(performance.timeOrigin + performance.now()),
        galleryPage: typeof state === 'undefined' ? null : state.view?.gallery_page ?? null,
        latestScroll: event(grid?.latestScroll),
        latestRender: event(grid?.latestRender),
        events: (grid?.events || []).slice(-40).map(event),
        // The latest deferral, resize and anchor restore, which a burst of renders can push out of the list.
        latest: Object.fromEntries([
          'group-update-deferred', 'resize-deferred', 'resize-applied', 'artist-tree-settlement-deferred',
          'scroll-anchor-restored', 'scroll-restore-settled', 'stabilization-scroll-reapplied',
          'scroll-jump', 'measure-completed',
        ].map((type) => {
          const entry = grid?.lastByType?.[type];
          return [type, entry && {
            ...event(entry),
            ...Object.fromEntries(['from', 'albumKey', 'sectionOccurrenceKey', 'offsetTop', 'capturedScrollTop',
              'phaseBefore', 'phaseAfter', 'sectionTop', 'caller', 'changed', 'topSpacerHeight',
              'layoutWidthBefore', 'layoutWidth', 'columnsBefore', 'columns', 'cardTrackWidthBefore', 'cardTrackWidth',
              'touchGestureActive'].filter(key => key in entry).map(key => [key, entry[key]])),
          }];
        })),
      };
    }, this.galleryScrollSelector);
  }

  // `atCurrentWidth`: after a viewport resize, also wait for the layout at the gallery's new width.
  async waitForVirtualGalleryMeasurementSettled(options = {}) {
    await this.waitForPageCondition(hasSettledVirtualGalleryMeasurement, {
      timeout: options.timeout || 5000,
    }, {
      galleryScrollSelector: this.galleryScrollSelector,
      atCurrentWidth: options.atCurrentWidth === true,
    });
  }

  async readCoverCacheState(productionUrl) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the production Cache Storage and diagnostics contract
    return this.page.evaluate(async (url) => {
      const diagnostics = globalThis.__ALBUM_HAVEN_GALLERY_COVER_CACHE__;
      const cache = await globalThis.caches.open(String(diagnostics?.cacheName || ''));
      // Stored covers name no file path: the key is the SHA-256 of the unversioned URL, and the
      // version they answer is the URL's `v` (gallery-cover-preview-cache.js storedCoverKey, coverVersionTag).
      const sha256Hex = async (text) => Array.from(
        new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', new globalThis.TextEncoder().encode(text))),
        (byte) => byte.toString(16).padStart(2, '0'),
      ).join('');
      const unversioned = new URL(url);
      unversioned.searchParams.delete('v');
      const source = `${unversioned.pathname}${unversioned.search}`;
      const response = await cache.match(`${unversioned.origin}/__album-haven-cover/${await sha256Hex(source)}`);
      const cachedVersion = String(response?.headers?.get?.('X-Album-Haven-Cover-Version') || '');
      const exactResponse = cachedVersion === (new URL(url).searchParams.get('v') || '') ? response : null;
      return {
        active: Array.isArray(diagnostics?.activeProductionUrls)
          && diagnostics.activeProductionUrls.includes(url),
        activeCount: Number(diagnostics?.activeCount || 0),
        cached: Boolean(exactResponse),
        cachedStatus: Number(exactResponse?.status || 0),
        cachedType: String(exactResponse?.headers?.get?.('content-type') || ''),
      };
    }, productionUrl);
  }

  async startAlbumCardMultiplicityObservation(expected) {
    // parity-check: allow-read-only-measurement-evaluate -- records how many cards match the one named album, with the cards added and removed, at every gallery mutation and checkpoint; reads only
    const observationHandle = await this.page.evaluateHandle((options) => {
      const gallery = document.querySelector('#artist-groups');
      if (!(gallery instanceof HTMLElement)) {
        throw new Error('Album-card multiplicity observation requires the mounted gallery.');
      }
      const normalize = (value) => String(value || '').replace(/\s+/gu, ' ').trim();
      const expectedArtist = normalize(options.artist);
      const expectedAlbum = normalize(options.album);
      const expectedYear = normalize(options.year);
      const samples = [];
      let mutationRecordCount = 0;
      let estimatedCount = 0;
      let recordPeakCount = 0;
      const countMatchingCardsInNode = (node) => {
        if (!(node instanceof Element)) return 0;
        const candidates = [
          ...(node.matches(options.albumCardWithinSectionSelector) ? [node] : []),
          ...node.querySelectorAll(options.albumCardWithinSectionSelector),
        ];
        return candidates.filter((card) => (
          normalize(card.querySelector(options.albumTitleSelector)?.textContent) === expectedAlbum
          && normalize(card.querySelector('.album-year')?.textContent ?? String(card.querySelector(options.albumYearSelector)?.textContent || '').match(new RegExp(options.albumYearPattern))?.[1] ?? '') === expectedYear
        )).length;
      };
      const readCount = () => {
        const sections = Array.from(document.querySelectorAll(options.artistSectionSelector));
        const contextName = normalize(document.querySelector(options.singleArtistContextSelector)
          ?.querySelector('[data-gallery-context-name]')?.textContent);
        const section = sections.find((candidate) => normalize(
          candidate.querySelector(options.artistHeadingWithinSectionSelector)?.textContent,
        ) === expectedArtist)
          || (sections.length === 1 && !sections[0].querySelector('.artist-name')
            && contextName === expectedArtist ? sections[0] : null);
        if (!(section instanceof HTMLElement)) return 0;
        return Array.from(section.querySelectorAll(options.albumCardWithinSectionSelector))
          .filter((card) => (
            normalize(card.querySelector(options.albumTitleSelector)?.textContent) === expectedAlbum
            && normalize(card.querySelector('.album-year')?.textContent ?? String(card.querySelector(options.albumYearSelector)?.textContent || '').match(new RegExp(options.albumYearPattern))?.[1] ?? '') === expectedYear
          )).length;
      };
      const inspect = (phase, records = []) => {
        mutationRecordCount += records.length;
        let matchingAdded = 0;
        let matchingRemoved = 0;
        records.forEach((record) => {
          if (record.type !== 'childList') return;
          matchingAdded += Array.from(record.addedNodes)
            .reduce((sum, node) => sum + countMatchingCardsInNode(node), 0);
          matchingRemoved += Array.from(record.removedNodes)
            .reduce((sum, node) => sum + countMatchingCardsInNode(node), 0);
          estimatedCount = Math.max(
            0,
            estimatedCount
              + Array.from(record.addedNodes)
                .reduce((sum, node) => sum + countMatchingCardsInNode(node), 0)
              - Array.from(record.removedNodes)
                .reduce((sum, node) => sum + countMatchingCardsInNode(node), 0),
          );
          recordPeakCount = Math.max(recordPeakCount, estimatedCount);
        });
        const count = readCount();
        if (!records.length) {
          estimatedCount = count;
          recordPeakCount = Math.max(recordPeakCount, count);
        }
        samples.push({
          phase: String(phase || ''),
          count,
          matchingAdded,
          matchingRemoved,
          mutationRecords: records.length,
        });
      };
      estimatedCount = readCount();
      recordPeakCount = estimatedCount;
      inspect('initial');
      const observer = new MutationObserver((records) => inspect('mutation', records));
      observer.observe(gallery, {
        attributes: true,
        childList: true,
        characterData: true,
        subtree: true,
      });
      return {
        checkpoint(phase) {
          const pending = observer.takeRecords();
          if (pending.length) inspect('pending-mutation', pending);
          inspect(phase);
          return samples.at(-1);
        },
        finish() {
          const pending = observer.takeRecords();
          if (pending.length) inspect('pending-mutation', pending);
          inspect('final');
          observer.disconnect();
          return {
            finalCount: samples.at(-1)?.count || 0,
            maxCount: Math.max(
              recordPeakCount,
              ...samples.map((sample) => sample.count),
            ),
            mutationRecordCount,
            samples: [...samples],
          };
        },
      };
    }, {
      album: String(expected.album || '').trim(),
      artist: String(expected.artist || '').trim(),
      year: String(expected.year || '').trim(),
      artistSectionSelector: this.artistSectionSelector,
      singleArtistContextSelector: this.albumCard.singleArtistContextSelector,
      artistHeadingWithinSectionSelector: this.artistHeadingWithinSectionSelector,
      albumCardWithinSectionSelector: this.albumCardWithinSectionSelector,
      albumTitleSelector: this.albumCard.titleButtonSelector,
      albumYearSelector: this.albumCard.yearWithinCardSelector,
      albumYearPattern: VISIBLE_ALBUM_YEAR_PATTERN,
    });
    let finished = false;
    return {
      // parity-check: allow-read-only-measurement-evaluate -- snapshot exact-card multiplicity without changing app state
      checkpoint: async (phase) => observationHandle.evaluate(
        (observation, label) => observation.checkpoint(label),
        String(phase || ''),
      ),
      finish: async () => {
        if (finished) return null;
        finished = true;
        // parity-check: allow-read-only-measurement-evaluate -- disconnect and read the gallery mutation observer
        const result = await observationHandle.evaluate((observation) => observation.finish());
        await observationHandle.dispose();
        return result;
      },
    };
  }

  async startStableAlbumTopologyObservation(expected = {}) {
    const identities = Array.isArray(expected.identities)
      ? expected.identities.map((identity) => ({
        album: String(identity.album || '').trim(),
        trackCount: String(identity.trackCount || '').trim(),
        year: String(identity.year || '').trim(),
      }))
      : [];
    const absentIdentities = Array.isArray(expected.absentIdentities)
      ? expected.absentIdentities.map((identity) => ({
        album: String(identity.album || '').trim(),
        year: String(identity.year || '').trim(),
      }))
      : [];
    if (!identities.length) {
      throw new Error('Stable album-topology observation requires album identities.');
    }
    // parity-check: allow-read-only-measurement-evaluate -- records every card of the artist's section (album, year, key, order, row top, track count) at every gallery mutation and checkpoint; reads only
    const observationHandle = await this.galleryScroll.evaluateHandle((gallery, options) => {
      const normalize = (value) => String(value || '').trim();
      const expectedIdentityKeys = options.identities.map(
        ({ album, year }) => `${album}\u0000${year}`,
      );
      const expectedTrackCounts = Object.fromEntries(options.identities.map(
        ({ album, trackCount, year }) => [`${album}\u0000${year}`, trackCount],
      ));
      const absentIdentityKeys = options.absentIdentities.map(
        ({ album, year }) => `${album}\u0000${year}`,
      );
      const samples = [];
      const violations = [];
      const cardNodeIds = new WeakMap();
      let nextCardNodeId = 1;
      let armed = false;
      let baseline = null;
      let mutationRecordCount = 0;

      const readSnapshot = (phase) => {
        const sections = Array.from(document.querySelectorAll(options.artistSectionSelector));
        const contextName = normalize(document.querySelector(options.singleArtistContextSelector)
          ?.querySelector('[data-gallery-context-name]')?.textContent);
        const section = sections.find((candidate) => normalize(
          candidate.querySelector(options.artistHeadingWithinSectionSelector)?.textContent,
        ) === options.artist)
          || (sections.length === 1 && !sections[0].querySelector('.artist-name')
            && contextName === options.artist ? sections[0] : null);
        const cards = section instanceof HTMLElement
          ? Array.from(section.querySelectorAll(options.albumCardWithinSectionSelector))
          : [];
        const sectionBounds = section instanceof HTMLElement
          ? section.getBoundingClientRect()
          : { top: 0 };
        const observedCards = cards.map((card, orderIndex) => {
          if (!cardNodeIds.has(card)) {
            cardNodeIds.set(card, nextCardNodeId);
            nextCardNodeId += 1;
          }
          const album = normalize(card.querySelector(options.albumTitleSelector)?.textContent);
          const year = normalize(card.querySelector('.album-year')?.textContent ?? String(card.querySelector(options.albumYearSelector)?.textContent || '').match(new RegExp(options.albumYearPattern))?.[1] ?? '');
          const row = card.closest(options.albumRowWithinSectionSelector) || card;
          const rowBounds = row.getBoundingClientRect();
          return {
            album,
            key: normalize(card.getAttribute('data-gallery-card-key')),
            nodeId: cardNodeIds.get(card),
            orderIndex,
            rowTop: Math.round(rowBounds.top - sectionBounds.top),
            trackCount: normalize(
              card.querySelector(options.albumTrackCountSelector)?.textContent,
            ),
            year,
          };
        });
        const matchingCards = observedCards.filter(({ album, year }) => (
          expectedIdentityKeys.includes(`${album}\u0000${year}`)
        ));
        return {
          phase: String(phase || ''),
          cards: observedCards,
          galleryRootConnected: gallery.isConnected
            && document.querySelector(options.galleryScrollSelector) === gallery,
          identities: matchingCards,
          identityCounts: Object.fromEntries(
            [...expectedIdentityKeys, ...absentIdentityKeys].map((identityKey) => [
            identityKey,
            observedCards.filter(({ album, year }) => (
              `${album}\u0000${year}` === identityKey
            )).length,
          ])),
        };
      };

      const sameTopology = (left, right) => (
        JSON.stringify(left.cards) === JSON.stringify(right.cards)
      );
      const inspect = (phase, records = []) => {
        mutationRecordCount += records.length;
        const sample = readSnapshot(phase);
        samples.push(sample);
        if (armed && baseline && !sameTopology(sample, baseline)) {
          violations.push(sample);
        }
        return sample;
      };

      const observer = new MutationObserver((records) => inspect('mutation', records));
      observer.observe(gallery, {
        attributes: true,
        childList: true,
        characterData: true,
        subtree: true,
      });
      inspect('initial');
      return {
        checkpoint(phase, shouldArm = false, strictArm = true) {
          const pending = observer.takeRecords();
          if (pending.length) inspect('pending-mutation', pending);
          const sample = inspect(phase);
          if (shouldArm && !armed) {
            const exactMultiplicity = expectedIdentityKeys.every(
              (identityKey) => sample.identityCounts[identityKey] === 1,
            );
            const exactTrackCounts = expectedIdentityKeys.every((identityKey) => {
              const expectedTrackCount = expectedTrackCounts[identityKey];
              if (!expectedTrackCount) return true;
              return sample.identities.find(
                ({ album, year }) => `${album}\u0000${year}` === identityKey,
              )?.trackCount === expectedTrackCount;
            });
            const exactAbsence = absentIdentityKeys.every(
              (identityKey) => sample.identityCounts[identityKey] === 0,
            );
            if (
              !exactMultiplicity
              || !exactTrackCounts
              || !exactAbsence
              || sample.identities.length !== expectedIdentityKeys.length
            ) {
              if (!strictArm) {
                armed = true;
                baseline = sample;
                return {
                  armFailure: {
                    exactAbsence,
                    exactMultiplicity,
                    exactTrackCounts,
                    matchingIdentityCount: sample.identities.length,
                  },
                  armed,
                  baseline,
                  sample,
                  violationCount: violations.length,
                };
              }
              throw new Error(
                `Cannot arm stable album topology from ${JSON.stringify(sample)}.`,
              );
            }
            armed = true;
            baseline = sample;
          }
          return {
            armed,
            baseline,
            sample,
            violationCount: violations.length,
          };
        },
        finish() {
          const pending = observer.takeRecords();
          if (pending.length) inspect('pending-mutation', pending);
          const finalSample = inspect('final');
          observer.disconnect();
          return {
            armed,
            baseline,
            finalSample,
            mutationRecordCount,
            samples: [...samples],
            violations: [...violations],
          };
        },
      };
    }, {
      artist: String(expected.artist || '').trim(),
      identities,
      absentIdentities,
      artistSectionSelector: this.artistSectionSelector,
      singleArtistContextSelector: this.albumCard.singleArtistContextSelector,
      artistHeadingWithinSectionSelector: this.artistHeadingWithinSectionSelector,
      albumCardWithinSectionSelector: this.albumCardWithinSectionSelector,
      albumRowWithinSectionSelector: this.albumRowWithinSectionSelector,
      albumTitleSelector: this.albumCard.titleButtonSelector,
      albumTrackCountSelector: this.albumCard.trackCountWithinCardSelector,
      albumYearSelector: this.albumCard.yearWithinCardSelector,
      albumYearPattern: VISIBLE_ALBUM_YEAR_PATTERN,
      galleryScrollSelector: this.galleryScrollSelector,
    });
    let finished = false;
    return {
      // parity-check: allow-read-only-measurement-evaluate -- arm or sample exact production-card identity, order, and row geometry
      checkpoint: async (phase, options = {}) => observationHandle.evaluate(
        (observation, input) => observation.checkpoint(
          input.phase,
          input.arm,
          input.strictArm,
        ),
        {
          arm: options.arm === true,
          phase: String(phase || ''),
          strictArm: options.strict !== false,
        },
      ),
      finish: async () => {
        if (finished) return null;
        finished = true;
        // parity-check: allow-read-only-measurement-evaluate -- disconnect and read the stable gallery-topology observer
        const result = await observationHandle.evaluate((observation) => observation.finish());
        await observationHandle.dispose();
        return result;
      },
    };
  }
}
