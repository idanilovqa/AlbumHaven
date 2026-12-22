import { readFileSync } from 'node:fs';

import { CDPDocumentEvents } from './cdpDocumentEvents.js';

// The gallery's bounded source-totals wait (gallery-main-interactions.js): one /home-data?source_totals=1
// read, then one retry per delay while a source scope is pending, at one inventory revision. Each read
// only updates the source totals; it never answers for the gallery.
const SOURCE_TOTALS_RESPONSE_KEYS = new Set([
  'source_totals_by_scope', 'pending_source_scopes', 'inventory_mutation_revision',
]);
export const SOURCE_TOTALS_READ_LIMIT = (() => {
  const runtime = readFileSync(new URL(
    '../../../music_app/static/js/runtime/gallery-main-interactions.js', import.meta.url,
  ), 'utf8');
  const delays = runtime.match(/const PENDING_SOURCE_TOTALS_RETRY_DELAYS_MS = \[([^\]]*)\]/u);
  if (!delays) throw new Error('gallery-main-interactions.js no longer declares its source-totals retry delays');
  return 1 + delays[1].split(',').filter(value => value.trim()).length;
})();

export function isSourceTotalsUrl(value) {
  const requestUrl = value instanceof URL ? value : new URL(String(value));
  return requestUrl.pathname === '/home-data'
    && ['1', 'true', 'yes', 'on'].includes(
      String(requestUrl.searchParams.get('source_totals') || '').trim().toLowerCase(),
    );
}

// Totals and nothing else: no album rows, gallery page, sidebar or surface.
function sourceTotalsShapeError(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return 'is not an object';
  const extra = Object.keys(payload).filter(key => !SOURCE_TOTALS_RESPONSE_KEYS.has(key));
  if (extra.length) return `carries more than totals: ${extra.sort().join(', ')}`;
  const totals = payload.source_totals_by_scope;
  if (!totals || typeof totals !== 'object' || Array.isArray(totals)) return 'has no source_totals_by_scope';
  for (const [scope, total] of Object.entries(totals)) {
    const keys = Object.keys(total || {}).sort();
    if (keys.join(',') !== 'album_count,artist_count'
      || !keys.every(key => Number.isFinite(Number(total[key])))) {
      return `carries more than totals for scope "${scope}": ${keys.join(', ')}`;
    }
  }
  if (!Array.isArray(payload.pending_source_scopes)) return 'has no pending_source_scopes list';
  if (!Number.isSafeInteger(payload.inventory_mutation_revision)) return 'has no inventory revision';
  return null;
}

// The search's Loose Tracks prefetch shares /view-data and the query but carries no gallery
// (server: _is_postgres_search_loose_tracks_prefetch_request), so it never answers for the view.
export function isSearchLooseTracksPrefetchUrl(value) {
  const requestUrl = value instanceof URL ? value : new URL(String(value));
  const flag = (name) => ['1', 'true', 'yes', 'on'].includes(
    String(requestUrl.searchParams.get(name) || '').trim().toLowerCase(),
  );
  return requestUrl.pathname === '/view-data'
    && Boolean(String(requestUrl.searchParams.get('q') || '').trim())
    && !String(requestUrl.searchParams.get('payload_tier') || '').trim()
    && flag('omit_sidebar') && flag('include_non_album') && flag('include_library_wide_non_album');
}

function readViewDataRequest(request, sequence) {
  const requestUrl = new URL(request.url());
  if (!['/view-data', '/home-data'].includes(requestUrl.pathname)) return null;
  if (isSearchLooseTracksPrefetchUrl(requestUrl)) return null;
  const scopeParams = new URLSearchParams(requestUrl.searchParams);
  for (const key of ['payload_tier', 'gallery_offset', 'gallery_cursor', 'gallery_page_direction', 'omit_sidebar']) {
    scopeParams.delete(key);
  }
  scopeParams.sort();
  // An earlier root page, loaded above the shown one, extends the gallery; the page it was loaded above keeps
  // the forward cursor the gallery continues from, so it stays the authority (FTC-TAGS-050).
  const earlierPage = requestUrl.searchParams.get('gallery_page_direction') === 'previous';
  return {
    gallery: requestUrl.pathname === '/view-data'
      && ['', 'albums', 'library'].includes(requestUrl.searchParams.get('surface') || ''),
    append: Boolean(requestUrl.searchParams.get('gallery_cursor'))
      || Number(requestUrl.searchParams.get('gallery_offset') || 0) > 0,
    scope: `${requestUrl.pathname}?${scopeParams}`,
    categoryScope: JSON.stringify(requestUrl.searchParams.getAll('category').sort()),
    search: Boolean(String(requestUrl.searchParams.get('q') || '').trim()),
    payloadTier: String(requestUrl.searchParams.get('payload_tier') || '').trim().toLowerCase(),
    full: !earlierPage && !['sidebar', 'search_preview'].includes(
      String(requestUrl.searchParams.get('payload_tier') || '').trim().toLowerCase(),
    ),

    sequence,
    url: request.url(),
  };
}

function isSaveTaskRequest(request) {
  if (typeof request?.method !== 'function' || request.method() !== 'GET') return false;
  const requestUrl = new URL(request.url());
  return /^\/utilities\/save-task\/[^/]+$/u.test(requestUrl.pathname);
}

function normalizeVisibleText(value) {
  return String(value || '').trim().replace(/\s+/gu, ' ');
}

function sameTextEntries(left = [], right = []) {
  return left.length === right.length
    && left.every((value, index) => value === right[index]);
}

export function hasStableDomEvidence(initial = {}, final = {}) {
  return Boolean(initial.attachedMatch) === Boolean(final.attachedMatch)
    && sameTextEntries(initial.attachedArtists, final.attachedArtists)
    && sameTextEntries(initial.sidebarArtists, final.sidebarArtists);
}

export function hasAppliedCanonicalArtist(canonicalArtists = [], attachedArtists = []) {
  const canonicalNames = new Set(
    canonicalArtists.map(normalizeVisibleText).filter(Boolean),
  );
  return attachedArtists
    .map(normalizeVisibleText)
    .filter(Boolean)
    .some((artist) => canonicalNames.has(artist));
}

export function hasAppliedCanonicalArtistSurface(
  canonicalArtists = [],
  attachedArtists = [],
  state = {},
) {
  const normalizedCanonical = canonicalArtists.map(normalizeVisibleText).filter(Boolean);
  const normalizedAttached = attachedArtists.map(normalizeVisibleText).filter(Boolean);
  if (normalizedCanonical.length > 0) {
    return hasAppliedCanonicalArtist(normalizedCanonical, normalizedAttached);
  }
  return normalizedAttached.length === 0 && Boolean(
    state.settledEmpty
    || (state.payloadPresent && !state.loaderVisible),
  );
}

export function isRootGalleryContinuationUrl(value) {
  if (!URL.canParse(value)) return false;
  const url = new URL(value);
  return url.pathname === '/view-data' && Boolean(url.searchParams.get('gallery_cursor'))
    && !['q', 'artist', 'playlist'].some(key => url.searchParams.get(key))
    && (!url.searchParams.get('surface') || url.searchParams.get('surface') === 'albums');
}

export function hasCompleteCanonicalAlbumInventory(payload) {
  return Boolean(payload) && String(payload.payload_tier || 'full').trim().toLowerCase() === 'full';
}

export function matchesAccumulatedRootProjection(payload, projection, allowLaterPage = false) {
  if (!payload?.gallery_page?.revision || !projection?.gallery_page) return false;
  if (payload.query || payload.selected_artist || projection.query || projection.selected_artist
      || projection.busy || projection.pendingViewTransition || projection.surface !== 'albums') return false;
  const page = payload.gallery_page;
  const applied = projection.gallery_page;
  return page.revision === applied.revision && (allowLaterPage || (page.next_cursor === applied.next_cursor
    && page.has_more === applied.has_more))
    && String(payload.gallery_scope || 'all') === String(projection.gallery_scope || 'all')
    && JSON.stringify(payload.visible_library_categories || [])
      === JSON.stringify(projection.visible_library_categories || [])
    && Array.isArray(projection.artist_groups);
}

export function readAppliedAlbumTargetEvidence(observation, projection, bootstrap, expected) {
  // A sidebar-only clear drops the current full response, but the product may
  // restore its already-loaded family without another request.
  const retainedFamily = !observation.latestFullPayload && projection?.authoritativeMountedFamily === true
    && projection.selected_artist && !projection.query && !projection.locationQuery
    && projection.locationArtist === projection.selected_artist
    ? observation.retainedFamilyPayload : null;
  const payload = observation.latestFullPayload || retainedFamily;
  const rootAnchor = matchesAccumulatedRootProjection(payload, projection) ? payload
    : matchesAccumulatedRootProjection(bootstrap, projection, true) ? bootstrap : null;
  const observed = readCanonicalAlbumTargetEvidence(observation, expected);
  const applied = readCanonicalAlbumTargetEvidence({ latestFullPayload: projection }, expected);
  const settled = projection && !projection.busy && !projection.pendingViewTransition && projection.surface === 'albums';
  const sameFilters = payload && settled
    && String(payload.gallery_scope || 'all') === String(projection.gallery_scope || 'all')
    && ['visible_library_categories', 'related_filter_artists'].every(key => JSON.stringify([...(payload[key] || [])].sort()) === JSON.stringify([...(projection[key] || [])].sort()))
    && Boolean(payload.primary_filter_active) === Boolean(projection.primary_filter_active);
  const sameQuery = String(payload?.query || '') === String(projection?.query || '');
  const sameScope = sameFilters && sameQuery
    && String(payload.selected_artist || '') === String(projection.selected_artist || '');
  const localSelection = sameFilters && (sameQuery || (!projection.query && projection.selected_artist
    && !projection.locationQuery && projection.locationArtist === projection.selected_artist));
  let unprovenFamilyIdentity = false;
  const inventory = (view) => {
    const groups = new Map();
    for (const field of ['artist_groups', 'primary_artist_groups', 'family_artist_groups']) {
      for (const group of view?.[field] || []) {
        const artist = String(group.artist || group.artist_display || '').trim();
        const albums = groups.get(artist) || new Set();
        for (const album of group.albums || []) {
          const identity = String(album.key || album.request_key || album.identity_key || album.album_ref || '').trim();
          const name = String(album.name || album.title || '').trim();
          if (retainedFamily && (!artist || !identity || !name)) unprovenFamilyIdentity = true;
          albums.add(retainedFamily
            ? JSON.stringify([identity, name])
            : String(album.key || album.name || album.title || ''));
        }
        groups.set(artist, albums);
      }
    }
    return groups;
  };
  const sourceGroups = inventory(payload);
  const appliedGroups = inventory(projection);
  const familyScope = localSelection && projection.authoritativeMountedFamily === true
    && Boolean(projection.selected_artist);
  const completeFamily = familyScope && !unprovenFamilyIdentity && appliedGroups.size > 0 && [...appliedGroups].every(([artist, albums]) => {
    const sourceAlbums = sourceGroups.get(artist);
    return sourceAlbums?.size === albums.size && [...albums].every(album => sourceAlbums.has(album));
  });
  const sourceMatch = rootAnchor
    ? readCanonicalAlbumTargetEvidence({ latestFullPayload: rootAnchor }, expected).canonicalMatch
    : (retainedFamily ? readCanonicalAlbumTargetEvidence({ latestFullPayload: retainedFamily }, expected).canonicalMatch
      : observed.canonicalMatch) && (!familyScope || appliedGroups.has(String(expected.artist || '').trim()));
  const acceptedScope = Boolean(retainedFamily ? completeFamily : rootAnchor || sameScope || localSelection);
  return {
    ...(acceptedScope ? applied : observed),
    canonicalMatch: Boolean(sourceMatch || applied.canonicalMatch),
    canonicalReadyMatch: Boolean(acceptedScope && applied.canonicalMatch && (rootAnchor || sourceMatch)),
    canonicalInventoryComplete: Boolean(rootAnchor ? projection.gallery_page.has_more === false
      : (sameScope || completeFamily) && (retainedFamily
        ? completeFamily && hasCompleteCanonicalAlbumInventory(retainedFamily) : observed.canonicalInventoryComplete)),
    canonicalQuery: String((acceptedScope ? projection?.query : payload?.query) || ''),
  };
}

export function readCanonicalArtistGroups(payload = {}) {
  const groupsByArtist = new Map();
  for (const field of ['artist_groups', 'primary_artist_groups', 'family_artist_groups']) {
    for (const group of Array.isArray(payload?.[field]) ? payload[field] : []) {
      const artist = String(group?.artist || group?.artist_display || '').trim();
      if (!artist) continue;
      const albums = (Array.isArray(group?.albums) ? group.albums : [])
        .map((album) => String(album?.name || album?.title || '').trim())
        .filter(Boolean);
      const current = groupsByArtist.get(artist) || { artist, albums: [] };
      current.albums = [...new Set([...current.albums, ...albums])];
      groupsByArtist.set(artist, current);
    }
  }
  return [...groupsByArtist.values()];
}

function readCompletedSaveTaskAlbums(payload = {}) {
  if (payload?.ok !== true) return [];
  if (String(payload?.status || '').trim().toLowerCase() !== 'completed') return [];
  if (!Array.isArray(payload?.updated_albums)) return [];
  const albums = payload.updated_albums.map((album) => ({
    artist: String(album?.album_artist || album?.artist || album?.artist_display || '').trim(),
    identity: String(
      album?.key || album?.request_key || album?.identity_key || album?.album_ref || '',
    ).trim(),
    name: String(album?.name || album?.title || '').trim(),
  }));
  if (albums.some(({ artist, identity, name }) => !artist || !identity || !name)) return [];
  const identities = new Set(albums.map((album) => album.identity));
  if (identities.size !== albums.length) return [];
  return albums;
}

export function readCanonicalAlbumTargetEvidence(observation = {}, expected = {}) {
  const expectedAlbum = String(expected.album || '').trim();
  const expectedArtist = String(expected.artist || '').trim();
  const fullGroups = readCanonicalArtistGroups(observation.latestFullPayload);
  const pageGroups = observation.observedGalleryGroups || [];
  const familyAlbums = observation.observedFamilyAlbums || [];
  const presenceGroups = [...fullGroups, ...pageGroups,
    ...familyAlbums.map((album) => ({ artist: album.artist, albums: [album.name] }))];
  const mutationPayloads = Array.isArray(observation.completedCanonicalMutationPayloads)
    ? observation.completedCanonicalMutationPayloads
    : [observation.latestCompletedSaveTaskPayload].filter(Boolean);
  const completedAlbumsByIdentity = new Map();
  for (const payload of mutationPayloads) {
    for (const album of readCompletedSaveTaskAlbums(payload)) {
      completedAlbumsByIdentity.set(album.identity, album);
    }
  }
  const completedAlbums = [...completedAlbumsByIdentity.values()];
  const fullMatch = fullGroups.some(
    (group) => group.artist === expectedArtist && group.albums.includes(expectedAlbum),
  );
  const completedSaveTaskMatch = completedAlbums.some(
    (album) => album.artist === expectedArtist && album.name === expectedAlbum,
  );
  const observedMatch = presenceGroups.some(
    (group) => group.artist === expectedArtist && group.albums.includes(expectedAlbum),
  );
  const observedAlbums = [...new Set([
    ...presenceGroups.flatMap((group) => group.albums),
    ...completedAlbums.map((album) => album.name),
  ])];
  const observedArtists = [...new Set([
    ...presenceGroups.map((group) => group.artist),
    ...completedAlbums.map((album) => album.artist),
  ].filter(Boolean))];

  return {

    canonicalInventoryComplete: hasCompleteCanonicalAlbumInventory(observation.latestFullPayload),
    canonicalMatch: observedMatch || completedSaveTaskMatch,

    canonicalSource: completedSaveTaskMatch
      ? 'completed-save-task'
      : (fullMatch ? 'full-view' : (observedMatch ? 'observed-gallery' : '')),
    observedAlbums,
    observedArtists,
  };
}

export class ProductionViewObserver {
  constructor(page, events = new CDPDocumentEvents(page)) {
    this.events = events;
    this.activeRequests = new Map();
    this.latestFullPayload = null;
    this.latestGalleryPage = null;
    this.latestGalleryPageError = null;
    this.latestGalleryRequestSequence = 0;
    this.latestFullPayloadError = null;
    this.latestFullRequestSequence = 0;
    this.latestFullRequestUrl = '';
    this.latestFullPayloadRead = null;
    this.latestCompletedSaveTaskPayload = null;
    this.completedCanonicalMutationPayloads = [];
    this.authorityGeneration = 0;
    this.nextRequestSequence = 0;
    this.nextSaveTaskRequestSequence = 0;
    this.latestSaveTaskRequestSequence = 0;
    this.pendingPayloadReads = new Map();
    this.requestDetails = new WeakMap();
    this.stateRevision = 0;
    this.topologyRevision = 0;
    this.galleryScope = null;
    this.galleryArtistTopologies = new Map();
    this.observedGalleryGroups = new Map();
    this.observedFamilyAlbums = new Map();
    this.retainedFamilyPayload = null;
    this.categoryScope = null;
    this.galleryGeneration = 0;
    this.mutationGeneration = 0;
    this.galleryPayloadObserved = false;
    this.bootstrapPresenceEligible = false;
    this.sourceTotalsReadsByRevision = new Map();
    this.sourceTotalsViolation = null;
    this.supersededReadSequence = 0;

    this.documentGeneration = 0;
    const resetDocumentObservation = () => {
      this.documentGeneration += 1;
      this.topologyRevision += 1;
      this.galleryArtistTopologies.clear();
      this.observedGalleryGroups.clear();
      this.clearFamilyEvidence();
      this.categoryScope = null;
      this.galleryGeneration += 1;
      this.galleryPayloadObserved = false;
      this.galleryScope = null;
      this.bootstrapPresenceEligible = true;
      this.authorityGeneration += 1;
      this.activeRequests.clear();
      this.latestFullPayload = null;
      this.latestGalleryPage = null;
      this.latestGalleryPageError = null;
      this.latestGalleryRequestSequence = 0;
      this.latestFullPayloadError = null;
      this.latestFullRequestSequence = 0;
      this.latestFullRequestUrl = '';
      this.latestFullPayloadRead = null;
      this.latestCompletedSaveTaskPayload = null;
      this.completedCanonicalMutationPayloads = [];
      this.pendingPayloadReads.clear();
      this.navigationPending = false;
      this.sourceTotalsReadsByRevision.clear();
      this.stateRevision += 1;
    };
    events.on('documentcommitted', resetDocumentObservation);
    // Until the requested document commits, the current page may lose in-flight reads to it.
    this.navigationPending = false;
    events.on('documentrequested', () => { this.navigationPending = true; });
    events.on('documentabandoned', () => {
      this.navigationPending = false;
      for (const [key, detail] of this.pendingPayloadReads) {
        if (detail.supersededError === undefined) continue;
        this.pendingPayloadReads.delete(key);
        this.sourceTotalsViolation ||= `A source-totals response could not be read: ${detail.supersededError}`;
      }
      this.stateRevision += 1;
    });
    events.on('request', (request) => {
      if (isSaveTaskRequest(request)) {
        this.bootstrapPresenceEligible = false;
        const sequence = this.nextSaveTaskRequestSequence + 1;
        this.nextSaveTaskRequestSequence = sequence;
        this.latestSaveTaskRequestSequence = sequence;
        const saveTaskDetail = {
          authorityGeneration: this.authorityGeneration,
          documentGeneration: this.documentGeneration,
          full: false,
          kind: 'save-task',
          sequence,
          url: request.url(),
        };
        this.requestDetails.set(request, saveTaskDetail);
        this.activeRequests.set(request, saveTaskDetail);
        this.stateRevision += 1;
        return;
      }
      if (isSourceTotalsUrl(request.url())) {
        this.requestDetails.set(request, {
          documentGeneration: this.documentGeneration, full: false, kind: 'source-totals', url: request.url(),
        });
        return;
      }
      const detail = readViewDataRequest(request, this.nextRequestSequence + 1);
      if (!detail) return;
      // A live artist-tree refresh reads only the sidebar; the gallery keeps its authority.
      if (request.headers?.()['x-album-haven-view-purpose'] === 'artist-tree') return;
      // A search's Loose Tracks prefetch carries only library-wide non-album tracks.
      if (new URL(request.url()).searchParams.get('include_library_wide_non_album') === '1') return;
      detail.documentGeneration = this.documentGeneration;
      detail.mutationGeneration = this.mutationGeneration;
      this.nextRequestSequence = detail.sequence;
      this.bootstrapPresenceEligible = false;
      const galleryScopeChanged = detail.gallery
        && this.galleryScope !== null && this.galleryScope !== detail.scope;
      if (detail.full
        || (detail.gallery && !detail.append && detail.payloadTier !== 'search_preview')
        || galleryScopeChanged) {
        this.topologyRevision += 1;
        this.galleryArtistTopologies.clear();
        this.observedGalleryGroups.clear();
        this.galleryGeneration += 1;
        this.galleryPayloadObserved = false;
        this.latestFullPayload = null;
        this.latestFullRequestSequence = 0;
        this.latestFullPayloadRead = null;
        this.latestFullPayloadError = null;
      }
      if (detail.gallery) {
        if (this.categoryScope !== detail.categoryScope) this.clearFamilyEvidence();
        this.categoryScope = detail.categoryScope;
        if (galleryScopeChanged) {
          this.authorityGeneration += 1;
          this.latestCompletedSaveTaskPayload = null;
          this.completedCanonicalMutationPayloads = [];
        }
        this.galleryScope = detail.scope;
        this.latestGalleryRequestSequence = detail.sequence;
        this.latestGalleryPage = null;
        this.latestGalleryPageError = null;
      }
      detail.galleryGeneration = this.galleryGeneration;
      this.requestDetails.set(request, detail);
      this.activeRequests.set(request, detail);
      this.stateRevision += 1;
      if (detail.full) {
        this.authorityGeneration += 1;
        this.latestFullPayload = null;
        this.latestFullPayloadError = null;
        this.latestFullRequestSequence = detail.sequence;
        this.latestFullRequestUrl = detail.url;
        this.latestFullPayloadRead = null;
        this.latestCompletedSaveTaskPayload = null;
        this.completedCanonicalMutationPayloads = [];
      }
    });

    events.on('response', (response) => {
      const responseRequest = response.request();
      const detail = this.requestDetails.get(responseRequest);
      if (detail && detail.documentGeneration !== this.documentGeneration) return;
      if (detail?.kind === 'save-task') {
        if (!response.ok()) return;
        const pendingRead = `save-task:${detail.sequence}`;
        this.pendingPayloadReads.set(pendingRead, detail);
        this.stateRevision += 1;
        Promise.resolve(response.json())
          .then((payload) => {
            if (detail.sequence !== this.latestSaveTaskRequestSequence) return;
            if (detail.authorityGeneration !== this.authorityGeneration) return;
            if (detail.documentGeneration !== this.documentGeneration) return;
            if (payload?.ok !== true || String(payload?.status || '').trim().toLowerCase() !== 'completed') return;
            // A completed write invalidates pre-write reads even when no album remains.
            if (this.latestFullPayload || this.galleryPayloadObserved || this.observedFamilyAlbums.size) {
              this.topologyRevision += 1;
            }
            this.mutationGeneration += 1;
            this.galleryArtistTopologies.clear();
            this.clearFamilyEvidence();
            this.observedGalleryGroups.clear();
            this.galleryPayloadObserved = false;
            this.latestFullPayload = null;
            this.latestGalleryPage = null;
            const acceptedAlbums = readCompletedSaveTaskAlbums(payload);
            if (acceptedAlbums.length === 0) {
              this.latestCompletedSaveTaskPayload = null;
              this.completedCanonicalMutationPayloads = [];
              return;
            }
            const acceptedIdentities = new Set(acceptedAlbums.map((album) => album.identity));
            const existingIndex = this.completedCanonicalMutationPayloads.findIndex((current) => {
              const currentIdentities = readCompletedSaveTaskAlbums(current)
                .map((album) => album.identity);
              return currentIdentities.length === acceptedIdentities.size
                && currentIdentities.every((identity) => acceptedIdentities.has(identity));
            });
            if (existingIndex >= 0) {
              if (JSON.stringify(this.completedCanonicalMutationPayloads[existingIndex].updated_albums) !== JSON.stringify(payload.updated_albums)) {
                this.topologyRevision += 1;
              }
              this.completedCanonicalMutationPayloads[existingIndex] = payload;
            } else {
              this.topologyRevision += 1;
              this.completedCanonicalMutationPayloads.push(payload);
            }
            this.latestCompletedSaveTaskPayload = payload;
          })
          .catch((error) => {
            if (detail.documentGeneration !== this.documentGeneration) return;
            if (detail.authorityGeneration !== this.authorityGeneration) return;
            this.clearFamilyEvidence();
            this.latestFullPayloadError = String(
              error?.message || error || `Unable to parse save-task payload for ${detail.url}`,
            );
          })
          .finally(() => {
            this.pendingPayloadReads.delete(pendingRead);
            this.stateRevision += 1;
          });
        return;
      }
      if (detail?.kind === 'source-totals') {
        if (!response.ok()) return;
        Promise.resolve(response.json())
          .then((payload) => {
            if (detail.documentGeneration !== this.documentGeneration) return;
            const shapeError = sourceTotalsShapeError(payload);
            if (shapeError) {
              this.sourceTotalsViolation ||= `A source-totals response ${shapeError} (${detail.url}).`;
              return;
            }
            const revision = payload.inventory_mutation_revision;
            const reads = (this.sourceTotalsReadsByRevision.get(revision) || 0) + 1;
            this.sourceTotalsReadsByRevision.set(revision, reads);
            if (reads > SOURCE_TOTALS_READ_LIMIT) {
              this.sourceTotalsViolation ||= `${reads} source-totals reads at inventory revision ${revision} `
                + `exceed the retry limit of ${SOURCE_TOTALS_READ_LIMIT}.`;
            }
          })
          .catch((error) => {
            // A reload drops the replaced page's bodies; only the current page's reads count.
            if (detail.documentGeneration !== this.documentGeneration) return;
            const message = error?.message || error;
            // A navigation already requested aborts the page's in-flight reads before it commits. The read is
            // superseded by the replacement document's own totals only if that document commits.
            if (this.navigationPending) {
              this.pendingPayloadReads.set(`source-totals-superseded:${++this.supersededReadSequence}`,
                { url: detail.url, supersededError: String(message) });
              return;
            }
            this.sourceTotalsViolation ||= `A source-totals response could not be read: ${message}`;
          })
          .finally(() => { this.stateRevision += 1; });
        return;
      }
      if (!detail || (!detail.full && !detail.gallery)) return;
      if (detail.mutationGeneration !== this.mutationGeneration
        || detail.galleryGeneration !== this.galleryGeneration) return;
      if (!response.ok()) {
        const recordHttpFailure = () => {
          if (detail.mutationGeneration !== this.mutationGeneration || detail.galleryGeneration !== this.galleryGeneration) return;
          if (detail.gallery && detail.documentGeneration === this.documentGeneration
            && detail.sequence === this.latestGalleryRequestSequence) {
            this.clearFamilyEvidence();
            this.latestGalleryPageError = `HTTP ${response.status()} for ${detail.url}`;
            this.stateRevision += 1;
          }
          if (detail.documentGeneration === this.documentGeneration
            && detail.sequence === this.latestFullRequestSequence) {
            this.clearFamilyEvidence();
            this.latestFullPayloadError = `HTTP ${response.status()} for ${detail.url}`;
            this.stateRevision += 1;
          }
        };
        if (response.status() === 503 || (response.status() === 409 && detail.append)) {
          this.pendingPayloadReads.set(detail.sequence, detail);
          Promise.resolve(response.json())
            .then(payload => {
              const recoverable = response.status() === 409
                ? payload?.restart_required === true
                : ['search_projection_pending', 'gallery_projection_pending'].includes(payload?.code);
              if (!recoverable) recordHttpFailure();
            })
            .catch(recordHttpFailure)
            .finally(() => {
              this.pendingPayloadReads.delete(detail.sequence);
              this.stateRevision += 1;
            });
        } else {
          recordHttpFailure();
        }
        return;
      }
      this.pendingPayloadReads.set(detail.sequence, detail);
      this.stateRevision += 1;
      const payloadRead = Promise.resolve(response.json())
        .then((payload) => {
          if (detail.documentGeneration !== this.documentGeneration
            || detail.mutationGeneration !== this.mutationGeneration
            || detail.galleryGeneration !== this.galleryGeneration) return;
          if (detail.gallery) {
            if (detail.sequence === this.latestGalleryRequestSequence) {
              this.latestGalleryPage = payload?.gallery_page || null;
            }
            this.galleryPayloadObserved = true;
            for (const group of readCanonicalArtistGroups(payload)) {
              const current = this.observedGalleryGroups.get(group.artist);
              this.observedGalleryGroups.set(group.artist, {
                artist: group.artist,
                albums: [...new Set([...(current?.albums || []), ...group.albums])],
              });
            }
            for (const group of payload?.artist_groups || []) {
              this.galleryArtistTopologies.set(String(group.artist || group.artist_display || '').trim(),
                JSON.stringify((group.albums || []).map((album) => [
                  album.key, album.name || album.title, album.year, album.track_count_preview,
                ])));
            }
          }
          if (!detail.full) return;
          if (detail.documentGeneration !== this.documentGeneration
              || detail.sequence !== this.latestFullRequestSequence) return;
          const payloadTier = String(payload?.payload_tier || 'full').trim().toLowerCase();

          if (!['full', 'gallery_page'].includes(payloadTier)) {
            this.latestFullPayloadError = `Expected authoritative production view payload, received ${payloadTier || 'unknown'}`;

            return;
          }
          this.latestFullPayload = payload;
          this.latestFullPayloadError = null;
          this.clearFamilyEvidence();
          // Local family restoration reuses these exact server-returned identities.
          // The retained source can certify an exact mounted family, never a root page.
          if (detail.gallery && detail.search) {
            this.retainFamilyAlbums(payload);
          }
        })
        .catch((error) => {
          if (detail.mutationGeneration !== this.mutationGeneration
            || detail.galleryGeneration !== this.galleryGeneration) return;
          if (detail.gallery && detail.documentGeneration === this.documentGeneration
              && detail.sequence === this.latestGalleryRequestSequence) {
            this.clearFamilyEvidence();
            this.latestGalleryPageError = String(error?.message || error || 'Unable to parse gallery continuation');
          }
          if (detail.documentGeneration === this.documentGeneration
              && detail.sequence === this.latestFullRequestSequence) {
            this.clearFamilyEvidence();
            this.latestFullPayloadError = String(error?.message || error || 'Unable to parse production view payload');
          }
        })
        .finally(() => {
          this.pendingPayloadReads.delete(detail.sequence);
          this.stateRevision += 1;
        });
      if (detail.documentGeneration === this.documentGeneration
          && detail.sequence === this.latestFullRequestSequence) {
        this.latestFullPayloadRead = payloadRead;
      }
    });

    const finishRequest = (request) => {
      if (this.activeRequests.delete(request)) this.stateRevision += 1;
    };
    events.on('requestfinished', finishRequest);
    events.on('requestfailed', (request) => {
      const detail = this.requestDetails.get(request);
      finishRequest(request);
      // The page cancels its own root continuation when a local view claim replaces the gallery it would extend
      // (Browse from the Scan Page, FTC-OPS-017). Only a failure the page did not ask for is evidence.
      if (detail?.gallery && detail.append && request.canceled?.() === true) return;
      if (detail && (detail.mutationGeneration !== this.mutationGeneration
        || detail.galleryGeneration !== this.galleryGeneration)) return;
      if (detail?.gallery && detail.documentGeneration === this.documentGeneration
          && detail.sequence === this.latestGalleryRequestSequence) {
        this.clearFamilyEvidence();
        this.latestGalleryPageError = `Request failed for ${detail.url}`;
        this.stateRevision += 1;
      }
      if (detail?.full && detail.documentGeneration === this.documentGeneration
          && detail.sequence === this.latestFullRequestSequence) {
        this.clearFamilyEvidence();
        this.latestFullPayloadError = `Request failed for ${detail.url}`;
        this.stateRevision += 1;
      }
    });
  }

  async initialize() {
    await this.events.initialize();
    return this;
  }

  clearFamilyEvidence() {
    this.observedFamilyAlbums.clear();
    this.retainedFamilyPayload = null;
  }

  retainFamilyAlbums(payload) {
    if (hasCompleteCanonicalAlbumInventory(payload) && payload.family_artist_groups?.length) {
      this.retainedFamilyPayload = payload;
    }
    let changed = false;
    for (const group of payload?.family_artist_groups || []) {
      const artist = String(group?.artist || group?.artist_display || '').trim();
      for (const album of group?.albums || []) {
        const identity = String(album?.key || album?.request_key || album?.identity_key || album?.album_ref || '').trim();
        const name = String(album?.name || album?.title || '').trim();
        if (!artist || !identity || !name) continue;
        const previous = this.observedFamilyAlbums.get(identity);
        if (previous?.artist === artist && previous?.name === name) continue;
        this.observedFamilyAlbums.set(identity, { artist, identity, name });
        changed = true;
      }
    }
    return changed;
  }

  acceptBootstrapPresence(payload, stateRevision) {
    if (!this.bootstrapPresenceEligible || this.stateRevision !== stateRevision
      || this.activeRequests.size || this.pendingPayloadReads.size
      || this.latestFullPayloadError || this.latestGalleryPageError) return false;
    // Inline evidence stays category-bound; completeness requires an exact mounted family.
    // Never promote it to an observed full response or revive it after a request.
    if (Array.isArray(payload?.visible_library_categories)) {
      this.categoryScope = JSON.stringify([...payload.visible_library_categories].sort());
      if (this.retainFamilyAlbums(payload)) {
        this.topologyRevision += 1;
        this.stateRevision += 1;
      }
    }
    return true;
  }

  async dispose() {
    await this.events.close();
  }

  read() {
    if (this.events.observationError) throw this.events.observationError;
    if (this.sourceTotalsViolation) throw new Error(this.sourceTotalsViolation);
    const activeRequest = [...this.activeRequests.values()]
      .sort((left, right) => right.sequence - left.sequence)[0];
    return {
      activeRequestCount: this.activeRequests.size,
      activeRequestUrl: String(activeRequest?.url || ''),
      onlyRootContinuationsPending: this.activeRequests.size > 0
        && [...this.activeRequests.values()].every(detail => isRootGalleryContinuationUrl(detail.url))
        && [...this.pendingPayloadReads.values()].every(detail => isRootGalleryContinuationUrl(detail.url)),
      latestFullPayload: this.latestFullPayload,
      canonicalScopeComplete: this.latestFullPayload !== null,
      galleryPayloadObserved: this.galleryPayloadObserved,
      observedGalleryGroups: [...this.observedGalleryGroups.values()],
      observedFamilyAlbums: [...this.observedFamilyAlbums.values()],
      retainedFamilyPayload: this.retainedFamilyPayload,
      latestGalleryPage: this.latestGalleryPage,
      latestGalleryPageError: this.latestGalleryPageError,
      galleryBusy: [...this.activeRequests.values()].some((detail) => detail.gallery)
        || this.pendingPayloadReads.has(this.latestGalleryRequestSequence),
      latestFullPayloadError: this.latestFullPayloadError,
      requestGeneration: this.latestFullRequestSequence,
      latestFullRequestUrl: this.latestFullRequestUrl,
      latestCompletedSaveTaskPayload: this.latestCompletedSaveTaskPayload,
      completedCanonicalMutationPayloads: [...this.completedCanonicalMutationPayloads],
      pendingPayloadReadCount: this.pendingPayloadReads.size,
      stateRevision: this.stateRevision,
      topologyRevision: this.topologyRevision,
      galleryArtistTopologies: Object.fromEntries(this.galleryArtistTopologies),
      bootstrapPresenceEligible: this.bootstrapPresenceEligible,
      sourceTotalsReadsByRevision: Object.fromEntries(this.sourceTotalsReadsByRevision),
    };
  }

  async readLatestFullPayloadWhenSettled() {
    if (this.latestFullPayloadRead) await this.latestFullPayloadRead;
    return this.read();
  }
}

const observersByPage = new WeakMap();
export function getProductionViewObserver(page) {
  if (!observersByPage.has(page)) observersByPage.set(page, new ProductionViewObserver(page));
  return observersByPage.get(page);
}
