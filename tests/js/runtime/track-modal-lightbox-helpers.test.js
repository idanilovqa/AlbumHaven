const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { loadPendingProjectionFetch } = require('../helpers/pending-projection-fetch');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'track-modal-lightbox-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const albumDetailsCachePath = path.join(path.dirname(helperPath), 'album-details-cache.js');

class FakeClassList {
  constructor() {
    this.values = new Set();
  }

  add(...tokens) {
    tokens.forEach((token) => this.values.add(token));
  }

  remove(...tokens) {
    tokens.forEach((token) => this.values.delete(token));
  }

  contains(token) {
    return this.values.has(token);
  }
}

  class FakeElement {
    constructor(id = '') {
      this.id = id;
      this.hidden = true;
      this.dataset = {};
      this.attributes = new Map();
      this.listeners = new Map();
      this.classList = new FakeClassList();
      this.alt = '';
      this.src = '';
    }

  addEventListener(type, handler) {
    if (!this.listeners.has(type)) {
      this.listeners.set(type, []);
    }
    this.listeners.get(type).push(handler);
  }

  dispatchEvent(type, event = {}) {
    const listeners = this.listeners.get(type) || [];
    listeners.forEach((handler) => handler({
      preventDefault() {},
      target: this,
      ...event,
    }));
  }

  click(event = {}) {
    this.dispatchEvent('click', event);
  }

    closest(selector) {
      if (selector.includes('[hidden]')) return this.hidden ? this : null;
      return this;
    }

    getClientRects() {
      return this.hidden ? [] : [{}];
    }

    compareDocumentPosition() { return 4; }

    getAttribute(name) {
      if (name === 'src') return this.src;
      return this.attributes.get(name) || '';
    }

    setAttribute(name, value) {
      this.attributes.set(name, String(value));
      if (name === 'src') {
        this.src = String(value);
      }
    }

    removeAttribute(name) {
      this.attributes.delete(name);
      if (name === 'src') {
        this.src = '';
      }
      if (name === 'srcset') {
        this.srcset = '';
      }
    }
  }

class FakeHtmlElement extends FakeElement {}

function loadHelper(options = {}) {
  const trackModal = new FakeElement('track-modal');
  const trackModalClose = new FakeElement('track-modal-close');
  const trackModalTitle = new FakeElement('track-modal-title');
  const trackModalSubtitle = new FakeElement('track-modal-subtitle');
  const trackModalCover = new FakeElement('track-modal-cover');
  const mobileAlbumIdentity = new FakeElement('mobile-album-identity');
  const trackModalMissingWarning = new FakeElement('track-modal-missing-warning');
  const trackModalDuplicateWarning = new FakeElement('track-modal-duplicate-warning');
  const trackModalDuplicateTabs = new FakeElement('track-modal-duplicate-tabs');
  const trackModalList = new FakeElement('track-modal-list');
  const trackModalFooter = new FakeElement('track-modal-footer');
  const trackModalTabs = new FakeElement('track-modal-tabs');
  const trackModalEditTags = new FakeElement('track-modal-edit-tags');
  const trackModalFolder = new FakeElement('track-modal-folder');
  const utilityModal = new FakeElement('utility-modal');
  const lightboxOverlay = new FakeElement('image-lightbox');
  const lightboxLoading = new FakeElement('image-lightbox-loading');
  const lightboxImage = new FakeElement('image-lightbox-image');
  const lightboxPrev = new FakeElement('image-lightbox-prev');
  const lightboxNext = new FakeElement('image-lightbox-next');
  const openButton = new FakeHtmlElement('album-open-button');
  openButton.dataset.albumKey = 'alpha';
  const modalSchedulingEvents = [];
  const galleryImages = Array.isArray(options.galleryImageSources)
    ? options.galleryImageSources.map((src, index) => {
      const image = new FakeElement(`gallery-cover-${index}`);
      image.setAttribute('src', src);
      const removeAttribute = image.removeAttribute.bind(image);
      image.removeAttribute = (name) => {
        if (name === 'src') {
          modalSchedulingEvents.push(`suspend-gallery-src-${index}`);
        }
        removeAttribute(name);
      };
      return image;
    })
    : [];
  const galleryEl = {
    querySelectorAll(selector) {
      if (selector === 'img') return galleryImages;
      if (selector === 'img[data-modal-suspended-src]') {
        return galleryImages.filter((image) => Boolean(image.dataset.modalSuspendedSrc));
      }
      return [];
    },
  };
  const indexedAlbums = new Map(
    Array.isArray(options.initialAlbums) && options.initialAlbums.length
      ? options.initialAlbums.map((album) => [String(album.key || ''), album])
      : [['alpha', { key: 'alpha', name: 'Album Alpha' }]],
  );
  const elementsById = {
    'track-modal': trackModal,
    'track-modal-close': trackModalClose,
    'track-modal-title': trackModalTitle,
    'track-modal-subtitle': trackModalSubtitle,
    'track-modal-cover': trackModalCover,
    'track-modal-missing-warning': trackModalMissingWarning,
    'track-modal-duplicate-warning': trackModalDuplicateWarning,
    'track-modal-duplicate-tabs': trackModalDuplicateTabs,
    'track-modal-list': trackModalList,
    'track-modal-footer': trackModalFooter,
    'track-modal-tabs': trackModalTabs,
    'track-modal-edit-tags': trackModalEditTags,
    'track-modal-folder': trackModalFolder,
    'utility-modal': utilityModal,
    'image-lightbox': lightboxOverlay,
    'image-lightbox-loading': lightboxLoading,
    'image-lightbox-image': lightboxImage,
    'image-lightbox-prev': lightboxPrev,
    'image-lightbox-next': lightboxNext,
    'artist-groups': galleryEl,
  };
  const documentListeners = new Map();
  const context = {
    activeTagEditMutationClaim: options.activeTagEditMutationClaim || null,
    virtualGrid: options.virtualGrid,
    scheduleBrowserAnimationFrame: options.scheduleBrowserAnimationFrame,
    compactCurrentViewForIdle: options.compactCurrentViewForIdle,
    AbortController,
    Promise,
    Array,
    Map,
    HTMLElement: FakeHtmlElement,
    getComputedStyle(element) {
      const zIndex = element.id === 'image-lightbox' ? 4600
        : element.id === 'utility-modal' ? 112
          : element.classList.contains('is-above-settings') ? 114 : 100;
      return { zIndex: String(zIndex), position: 'fixed', opacity: '1', visibility: 'visible' };
    },
    document: {
      body: {
        classList: new FakeClassList(),
      },
      getElementById(id) {
        return elementsById[id] || null;
      },
      querySelectorAll(selector) {
        if (selector.includes('.track-modal')) return [trackModal, utilityModal, lightboxOverlay];
        if (selector === '[data-open-tracklist="1"]') {
          return [openButton];
        }
        return [];
      },
      addEventListener(type, handler) {
        if (!documentListeners.has(type)) {
          documentListeners.set(type, []);
        }
        documentListeners.get(type).push(handler);
      },
    },
    state: {
      status: {
        inventory_mutation_revision: Number(options.inventoryMutationRevision || 0),
      },
      modalReleases: [],
      modalReleaseIndex: 0,
      ui: {
        pendingSelectedArtistReconcileTimer: 0,
        pendingTrackModalLoadAlbumKey: '',
        pendingTrackModalLoadToken: 0,
      },
      gallery: {
        albumIndex: indexedAlbums,
      },
      utility: {
        loaded: Boolean(options.utilityLoaded),
      },
      busy: Boolean(options.busy),
      view: {
        query: '',
        selected_artist: '',
      },
      lightbox: {
        sourceAlbumKey: '',
        items: [],
        currentIndex: -1,
        panX: 0,
        panY: 0,
        dragging: false,
      },
    },
    getTrackModalElements() {
      return {
        overlay: trackModal,
        title: trackModalTitle,
        subtitle: trackModalSubtitle,
        cover: trackModalCover,
        missingWarning: trackModalMissingWarning,
        duplicateWarning: trackModalDuplicateWarning,
        duplicateTabs: trackModalDuplicateTabs,
        list: trackModalList,
        footer: trackModalFooter,
        tabs: trackModalTabs,
        editTags: trackModalEditTags,
        folder: trackModalFolder,
        close: trackModalClose,
      };
    },
    getLightboxElements() {
      return {
        overlay: lightboxOverlay,
        loading: lightboxLoading,
        image: lightboxImage,
        prev: lightboxPrev,
        next: lightboxNext,
      };
    },
    bindOverlayPointerOriginCalls: 0,
    bindOverlayPointerOrigin() {
      context.bindOverlayPointerOriginCalls += 1;
    },
    getAlbumReleaseSet(album) {
      return {
        releases: [album, { ...album, key: 'beta' }],
        selectedIndex: 0,
      };
    },
    decodedCoverDisplaySrc: () => options.heldCover || '',
    coverLoads: [],
    loadTrackModalCoverImage(image, coverSrc) {
      context.coverLoads.push({ image, coverSrc });
    },
    retainedCovers: [],
    galleryCoverPreviewCache: {
      retainImageObjectUrl(image, objectUrl) {
        context.retainedCovers.push({ image, objectUrl });
      },
    },
    hideVersionContextMenuCalls: 0,
    hideVersionContextMenu() {
      context.hideVersionContextMenuCalls += 1;
    },
    refreshOpenTrackModalVersionStateCalls: [],
    refreshOpenTrackModalVersionState(albumKey, album) {
      context.refreshOpenTrackModalVersionStateCalls.push({ albumKey, album });
    },
    renderTrackModalReleaseCalls: [],
    renderTrackModalReleaseAlbums: [],
    renderTrackModalRelease(album) {
      context.renderTrackModalReleaseCalls.push(album?.key || null);
      context.renderTrackModalReleaseAlbums.push(album);
    },
    syncMobileAlbumCompositionCalls: [],
    syncMobileAlbumComposition(album) {
      context.syncMobileAlbumCompositionCalls.push(album);
      mobileAlbumIdentity.textContent = [album?.album_artist, album?.name, album?.year]
        .filter(Boolean)
        .join(' - ');
    },
    mobileAlbumPagePresentations: [],
    presentMobileAlbumPage(album) {
      context.mobileAlbumPagePresentations.push({
        key: album?.key || null,
        title: trackModalTitle.textContent,
        list: trackModalList.innerHTML,
        mobileIdentity: mobileAlbumIdentity.textContent,
      });
    },
    attachSharedPlayerCalls: 0,
    attachSharedPlayer() {
      context.attachSharedPlayerCalls += 1;
    },
    clearPendingSelectedArtistReconcileCalls: 0,
    clearPendingSelectedArtistReconcile() {
      context.clearPendingSelectedArtistReconcileCalls += 1;
      context.state.ui.pendingSelectedArtistReconcileTimer = 0;
    },
    loadProblematicFilesCalls: [],
    loadProblematicFiles(force) {
      context.loadProblematicFilesCalls.push(force);
      return Promise.resolve();
    },
    fetchCalls: [],
    fetch(url, requestOptions = {}) {
      modalSchedulingEvents.push('fetch-album-details');
      context.fetchCalls.push({ url, requestOptions });
      if (typeof options.onFetchAlbumDetails === 'function') {
        return Promise.resolve(options.onFetchAlbumDetails({ context, indexedAlbums, url, requestOptions }));
      }
      const album = options.fetchedAlbum || indexedAlbums.get('alpha') || null;
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ ok: true, album }),
      });
    },
    modalSchedulingEvents,
    showToastCalls: [],
    showToast(message, tone, duration) {
      context.showToastCalls.push({ message, tone, duration });
    },
    cancelActiveLightboxPreloader() {
      const activePreloader = context.state.lightbox.activePreloader;
      if (!activePreloader) return;
      activePreloader.onload = null;
      activePreloader.onerror = null;
      context.state.lightbox.activePreloader = null;
    },
    escapeHtml(value) {
      return String(value);
    },
    albumHasDisplayCover(album) {
      return Boolean(album?.cover_ref || options.albumHasDisplayCover);
    },
    buildAlbumDisplayCoverUrlCalls: [],
    buildAlbumDisplayCoverUrl(album) {
      context.buildAlbumDisplayCoverUrlCalls.push(album);
      return '/cover.png';
    },
    buildTrackModalCoverVisualHtml() {
      return '<img alt="">';
    },
    console: {
      error(...args) {
        context.consoleErrorCalls.push(args);
      },
    },
    consoleErrorCalls: [],
    setLightboxZoomCalls: [],
    setLightboxZoom(zoom) {
      context.setLightboxZoomCalls.push(zoom);
    },
    updateLightboxNavStateCalls: 0,
    updateLightboxNavState() {
      context.updateLightboxNavStateCalls += 1;
    },
    stopLightboxDragCalls: 0,
    stopLightboxDrag() {
      context.stopLightboxDragCalls += 1;
    },
    showLightboxItemCalls: [],
    showLightboxItem(index) {
      context.showLightboxItemCalls.push(index);
      context.state.lightbox.currentIndex = index;
      return true;
    },
    getIndexedAlbum(key) {
      return indexedAlbums.get(key) || null;
    },
    getAlbumIdentity(album) {
      return String(album?.identity_key || album?.key || '');
    },
    getAlbumRequestKey(album) {
      return String(album?.request_key || album?.key || '');
    },
    tagEditViewMutationStillOwnsResources(claim) {
      return claim === context.activeTagEditMutationClaim;
    },
    overlayClickStartedOnOverlay() {
      return Boolean(options.overlayClickCloses);
    },
    getRepairConfirmElements() {
      return { overlay: { hidden: true } };
    },
    closeRepairConfirmModal() {
      context.closeRepairConfirmModalCalls += 1;
    },
    closeRepairConfirmModalCalls: 0,
    getCoverLookupModalElements() {
      return { overlay: { hidden: true } };
    },
    closeCoverLookupModal() {
      context.closeCoverLookupModalCalls += 1;
    },
    closeCoverLookupModalCalls: 0,
    getCoverLookupDeleteConfirmElements() {
      return { overlay: { hidden: true } };
    },
    closeCoverLookupDeleteConfirm() {
      context.closeCoverLookupDeleteConfirmCalls += 1;
    },
    closeCoverLookupDeleteConfirmCalls: 0,
    getUtilityModalElements() {
      return { overlay: utilityModal };
    },
    closeUtilityModal() {
      context.closeUtilityModalCalls += 1;
    },
    closeUtilityModalCalls: 0,
    getNonAlbumModalElements() {
      return { overlay: { hidden: true } };
    },
    closeNonAlbumModal() {
      context.closeNonAlbumModalCalls += 1;
    },
    closeNonAlbumModalCalls: 0,
    stepLightboxCalls: [],
    stepLightbox(direction) {
      context.stepLightboxCalls.push(direction);
    },
  };

  vm.createContext(context);
  loadPendingProjectionFetch(context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'album-artbox.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(albumDetailsCachePath, 'utf8'), context, { filename: albumDetailsCachePath });
  vm.runInContext(helperSource, context, { filename: helperPath });

  return {
    context,
    trackModal,
    trackModalCover,
    mobileAlbumIdentity,
    galleryImages,
    utilityModal,
    lightboxOverlay,
    lightboxImage,
    openButton,
    documentListeners,
  };
}

async function flushMicrotasks() {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));
}

// Owner 2026-12-09: "when I click into full size i don't want to see it being loading long time". Full-size art is
// downloaded and decoded ahead, two at a time, after the previews paint; only the covers the artboxes show.
function installFullSizeArtFakes(context) {
  const images = [];
  const idle = [];
  context.Image = class {
    constructor() { images.push(this); this.attributes = new Map(); }
    set src(value) { this._src = value; this.attributes.set('src', value); }
    get src() { return this._src || ''; }
    removeAttribute(name) { this.attributes.delete(name); if (name === 'src') this._src = ''; }
    decode() { return Promise.resolve(); }
  };
  context.requestIdleCallback = (callback) => { idle.push(callback); return idle.length; };
  context.cancelIdleCallback = (id) => { idle[id - 1] = null; };
  context.albumFullSizeArtUrl = (album, slot) => slot?.imageUrl || album?.fullCover || '';
  const runIdle = () => idle.splice(0).forEach((callback) => callback?.());
  return { images, runIdle };
}

function fakePreview(complete) {
  const listeners = {};
  return {
    complete,
    naturalWidth: complete ? 480 : 0,
    addEventListener(type, listener) { listeners[type] = listener; },
    paint() { this.complete = true; this.naturalWidth = 480; listeners.load?.(); },
  };
}

function fakeArtboxes({ front, frontIndex = 0, second = '' }) {
  const trigger = (source, extra = {}) => ({
    preview: fakePreview(false),
    getAttribute(name) { return name === 'data-cover-src' ? source : (name === 'data-selected-cover-index' ? String(frontIndex) : null); },
    querySelector() { return this.preview; },
    ...extra,
  });
  const frontTrigger = trigger(front);
  const secondTrigger = second ? trigger(second) : null;
  return {
    frontTrigger,
    secondTrigger,
    querySelector(selector) {
      if (selector.startsWith('.track-modal-additional-artbox')) return secondTrigger;
      return frontTrigger;
    },
    querySelectorAll: () => [],
  };
}

const orderedSlots = (count) => Array.from({ length: count }, (_, index) => ({
  selectionId: `s${index}`, imageUrl: `/cover?selection_id=s${index}`, unavailable: false,
}));

test('Album Details preloads the full size of each cover its artboxes show, after their previews paint, two at a time', async () => {
  const { context } = loadHelper();
  const { images, runIdle } = installFullSizeArtFakes(context);
  context.resolveAlbumDetailsCoverSlots = () => orderedSlots(3);
  const cover = fakeArtboxes({ front: '/cover?selection_id=s0', second: '/cover/second?v=1' });

  context.preloadAlbumDetailsFullSizeArt(cover, { key: 'alpha' });
  await flushMicrotasks();
  runIdle();
  assert.equal(images.length, 0, 'nothing downloads before the previews have painted');
  cover.frontTrigger.preview.paint();
  cover.secondTrigger.preview.paint();
  await flushMicrotasks();
  assert.equal(images.length, 0, 'the downloads wait for an idle moment');
  runIdle();
  assert.deepEqual(images.map((image) => image.src), ['/cover?selection_id=s0', '/cover?selection_id=s1']);
  assert.ok(images.every((image) => image.fetchPriority === 'low' && image.decoding === 'async'));
  images[0].onload();
  await flushMicrotasks();
  assert.equal(images.length, 3);
  images[1].onload();
  images[2].onload();
  await flushMicrotasks();
  assert.deepEqual(images.map((image) => image.src), [
    '/cover?selection_id=s0', '/cover?selection_id=s1', '/cover?selection_id=s2', '/cover/second?v=1',
  ], 'front cover first, then the rear covers, then the second artbox');
  images[3].onload();
  await flushMicrotasks();

  // A re-render of the same album (a cover switch) downloads nothing again.
  context.resolveAlbumDetailsCoverSlots = () => orderedSlots(3);
  context.preloadAlbumDetailsFullSizeArt(fakeArtboxes({ front: '/cover?selection_id=s1', frontIndex: 1, second: '/cover/second?v=1' }), { key: 'alpha' });
  await flushMicrotasks();
  runIdle();
  assert.equal(images.length, 4);
  assert.equal(context.claimFullSizeArtPreload('/cover?selection_id=s2').decoded, true);
});

test('bounded interaction: Album Details preloads at most four full-size pictures, whatever the album folder holds', async () => {
  // Owner 2026-12-09: only the covers the artboxes show, the first artbox's (at most three) and the second's.
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  await measureScalePair({
    id: 'js:runtime/track-modal-lightbox-helpers.js#planFullSizeArtPreload',
    small: 5,
    large: 5000,
    budgets: { itemsVisited: 3, requests: 4 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
    async run(folderImages) {
      const { context } = loadHelper();
      const { images, runIdle } = installFullSizeArtFakes(context);
      vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'album-details-components.js'), 'utf8'), context);
      const counter = createInteractionCounter();
      const ImageClass = context.Image;
      context.Image = class extends ImageClass {
        set src(value) { if (value) counter.count('requests'); super.src = value; }
        get src() { return super.src; }
      };
      const album = {
        key: 'folder', selected_covers_loaded: true,
        selected_covers: countedCollection(Array.from({ length: folderImages }, (_, index) => ({
          selection_id: `art-${index}`, image_url: `/cover?selection_id=art-${index}`,
        })), counter),
      };
      const cover = fakeArtboxes({ front: '/cover?selection_id=art-0', second: '/cover/second?v=1' });
      cover.frontTrigger.preview.paint();
      cover.secondTrigger.preview.paint();
      return counter.measure(async () => {
        context.preloadAlbumDetailsFullSizeArt(cover, album);
        await flushMicrotasks();
        runIdle();
        for (let index = 0; index < images.length; index += 1) {
          images[index].onload?.();
          await flushMicrotasks();
        }
      });
    },
  });
});

test('a selected artist gallery preloads the front cover of the cards on screen only; All artists, search and Loose Tracks none', async () => {
  const { context } = loadHelper();
  const { images, runIdle } = installFullSizeArtFakes(context);
  context.resolveAlbumDetailsCoverSlots = () => [];
  context.albumFullSizeArtUrl = (album) => `/cover/${album.key}`;
  const cards = Array.from({ length: 200 }, (_, index) => ({ key: `album-${index}`, getAttribute: () => `album-${index}` }));
  context.getIndexedAlbum = (key) => ({ key });
  context.visibleGalleryAlbumButtons = (_container, _scroll, limit) => cards.slice(0, limit);
  const plan = async (view) => {
    context.state.view = view;
    context.preloadVisibleGalleryFullSizeArt({}, {});
    await flushMicrotasks();
    runIdle();
    images.forEach((image) => image.onload?.());
    await flushMicrotasks();
    images.forEach((image) => image.onload?.());
    await flushMicrotasks();
  };
  await plan({ selected_artist: '', query: '', all_artists_active: true });
  await plan({ selected_artist: 'Artist', query: 'library search', all_artists_active: false });
  await plan({ selected_artist: '', query: '', all_artists_active: false });
  context.state.ui = { ...(context.state.ui || {}), looseTracksNavigationActive: true };
  await plan({ selected_artist: 'Artist', query: '', all_artists_active: false });
  context.state.ui.looseTracksNavigationActive = false;
  assert.equal(images.length, 0, 'All artists, a library search and Loose Tracks preload nothing');
  for (let pass = 0; pass < 12; pass += 1) await plan({ selected_artist: 'Artist', query: '', all_artists_active: false });
  assert.ok(images.length > 0);
  assert.ok(images.length <= 24, `the cards on screen, never the library (${images.length})`);
  assert.deepEqual([...new Set(images.map((image) => image.src))].length, images.length, 'no picture twice');
});

test('the viewer takes over a running or planned full-size preload instead of downloading it again', async () => {
  const { context } = loadHelper();
  const { images, runIdle } = installFullSizeArtFakes(context);
  context.resolveAlbumDetailsCoverSlots = () => orderedSlots(3);
  const cover = fakeArtboxes({ front: '/cover?selection_id=s0' });
  cover.frontTrigger.preview.paint();
  context.preloadAlbumDetailsFullSizeArt(cover, { key: 'alpha' });
  await flushMicrotasks();

  // Clicked before the idle moment: the planned picture starts at once, ahead of the rest.
  const front = context.claimFullSizeArtPreload('/cover?selection_id=s0');
  assert.equal(images.length, 1);
  assert.equal(images[0].fetchPriority, 'high');
  assert.equal(front.decoded, false);
  assert.equal(context.claimFullSizeArtPreload('/cover?selection_id=s0'), front, 'a second open shares the download');
  runIdle();
  assert.deepEqual(images.map((image) => image.src), ['/cover?selection_id=s0', '/cover?selection_id=s1'], 'still two at a time');
  images[0].onload();
  assert.equal(await front.ready, true);
  assert.equal(front.decoded, true);
  assert.deepEqual(images.map((image) => image.src), ['/cover?selection_id=s0', '/cover?selection_id=s1', '/cover?selection_id=s2']);
  assert.equal(context.claimFullSizeArtPreload('/cover/never-planned'), null);
});

test('leaving Album Details cancels its full-size downloads; a Save-Data connection preloads nothing', async () => {
  const { context } = loadHelper();
  const { images, runIdle } = installFullSizeArtFakes(context);
  context.resolveAlbumDetailsCoverSlots = () => orderedSlots(3);
  const cover = fakeArtboxes({ front: '/cover?selection_id=s0' });
  cover.frontTrigger.preview.paint();
  context.preloadAlbumDetailsFullSizeArt(cover, { key: 'alpha' });
  await flushMicrotasks();
  runIdle();
  assert.equal(images.length, 2);
  context.cancelFullSizeArtPreload();
  assert.ok(images.every((image) => image.src === ''), 'running downloads are cancelled');
  images[0].onload?.();
  await flushMicrotasks();
  assert.equal(images.length, 2, 'nothing more starts');
  assert.equal(context.claimFullSizeArtPreload('/cover?selection_id=s2'), null);

  context.navigator = { connection: { saveData: true } };
  context.preloadAlbumDetailsFullSizeArt(cover, { key: 'alpha' });
  await flushMicrotasks();
  runIdle();
  assert.equal(images.length, 2);
});

test('a gallery open never renders a split chooser, even from an older server', async () => {
  const { context } = loadHelper({
    onFetchAlbumDetails: () => ({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        ok: false,
        error: 'This album was split—choose the current release',
        resolution_kind: 'album_split',
        current_releases: [
          { album_id: 92, key: 'artist::left', name: 'Left Album', track_count: 4 },
          { album_id: 93, key: 'artist::right', name: 'Right Album', track_count: 5 },
        ],
      }),
    }),
  });

  context.openTrackModal({
    album_id: 17,
    key: 'artist::old',
    name: 'Old Album',
    preview_only: true,
    track_count: 9,
  });
  await flushMicrotasks();

  assert.equal(
    context.fetchCalls[0].url,
    '/album-details?album_key=artist%3A%3Aold&album_id=17',
  );
  const elements = context.getTrackModalElements();
  assert.doesNotMatch(elements.list.innerHTML, /data-track-modal-current-release/);
  assert.notEqual(elements.subtitle.textContent, 'This album was split—choose the current release');
  assert.equal(context.showToastCalls.length, 1);
});

test('a gallery card whose album is gone gives way to the refreshed gallery without a notice', async () => {
  const { context } = loadHelper({
    onFetchAlbumDetails: () => ({
      ok: false,
      status: 404,
      json: () => Promise.resolve({ ok: false, error: 'Album not found' }),
    }),
  });
  let galleryRefreshes = 0;
  context.refreshCurrentViewAfterBackgroundCompletion = async () => { galleryRefreshes += 1; };

  context.openTrackModal({ album_id: 17, key: 'artist::old', name: 'Old Album', preview_only: true });
  await flushMicrotasks();

  assert.equal(context.getTrackModalElements().overlay.hidden, true);
  assert.equal(galleryRefreshes, 1);
  // Owner (2026-11-21): the changed-album notice belongs only to a modal already open on the old album.
  assert.deepEqual(context.showToastCalls, []);
  assert.doesNotMatch(String(context.getTrackModalElements().list.innerHTML || ''), /data-track-modal-current-release/);
});

function splitByThisSessionResponses(chosen) {
  const releases = [
    { album_id: 92, album_key: 'artist::album::year::2014', name: 'Album', year: 2014, track_count: 1 },
    { album_id: 93, album_key: 'artist::album::year::2004', name: 'Album', year: 2004, track_count: 17 },
  ];
  return [
    { ok: false, status: 404, json: async () => ({ ok: false, error: 'Album not found' }) },
    {
      ok: false,
      status: 409,
      json: async () => ({ ok: false, resolution_kind: 'album_split', current_releases: releases }),
    },
    { ok: true, status: 200, json: async () => ({ ok: true, album: chosen }) },
  ];
}

const releaseThisSessionSplit = {
  album_id: 93,
  key: 'artist::album::year::2004',
  request_key: 'artist::album::year::2004',
  name: 'Album',
  year: 2004,
  preview_only: false,
  tracks: [{ path: 'one', title: 'Edited track' }],
};

test('a card this session split opens its own release by name and year, never a chooser', async () => {
  const responses = splitByThisSessionResponses(releaseThisSessionSplit);
  const { context } = loadHelper({ onFetchAlbumDetails: () => responses.shift() });
  const card = { album_id: 17, key: 'artist::album', name: 'Album', year: 2004, preview_only: true };

  context.rememberLocallyEditedAlbum(card);
  context.openTrackModal(card);
  await flushMicrotasks();

  assert.deepEqual(context.fetchCalls.map(({ url }) => url), [
    '/album-details?album_key=artist%3A%3Aalbum&album_id=17',
    '/album-details?album_key=artist%3A%3Aalbum&album_id=17&resolve_lineage=1',
    '/album-details?album_key=artist%3A%3Aalbum%3A%3Ayear%3A%3A2004&album_id=93',
  ]);
  assert.equal(context.getTrackModalElements().overlay.hidden, false);
  assert.deepEqual(context.showToastCalls, []);
  assert.doesNotMatch(context.getTrackModalElements().list.innerHTML, /Current releases|data-track-modal-current-release/);
});

test('inventory refresh follows the release this session split instead of closing', async () => {
  const open = { ...releaseThisSessionSplit, album_id: 17, key: 'artist::album', request_key: 'artist::album' };
  const responses = splitByThisSessionResponses(releaseThisSessionSplit);
  const { context } = loadHelper({ initialAlbums: [open], onFetchAlbumDetails: () => responses.shift() });
  context.rememberLocallyEditedAlbum(open);
  context.state.modalReleases = [open];
  context.state.modalReleaseIndex = 0;
  context.getTrackModalElements().overlay.hidden = false;

  assert.equal(await context.refreshOpenTrackModalAfterInventoryMutation(), true);
  await flushMicrotasks();

  assert.equal(context.fetchCalls.at(-1).url, '/album-details?album_key=artist%3A%3Aalbum%3A%3Ayear%3A%3A2004&album_id=93');
  assert.equal(context.getTrackModalElements().overlay.hidden, false);
  assert.deepEqual(context.showToastCalls, []);
});

test('inventory refresh keeps an album this session renamed open until its save rebinds it', async () => {
  // FTC-TAGS-008: a rename and re-year derives "artist::renamed" while the server adds ::year::2027.
  const open = { album_id: 17, key: 'artist::renamed', request_key: 'artist::renamed', name: 'Renamed', year: 2027,
    preview_only: false, tracks: [{ path: 'one', title: 'Track' }] };
  const notFound = { ok: false, status: 404, json: async () => ({ ok: false, error: 'Album not found' }) };
  const { context } = loadHelper({ initialAlbums: [open], onFetchAlbumDetails: () => notFound });
  context.rememberLocallyEditedAlbum(open);
  context.state.modalReleases = [open];
  context.state.modalReleaseIndex = 0;
  context.getTrackModalElements().overlay.hidden = false;

  assert.equal(await context.refreshOpenTrackModalAfterInventoryMutation(), false);
  await flushMicrotasks();

  assert.equal(context.getTrackModalElements().overlay.hidden, false);
  assert.deepEqual(context.showToastCalls, []);
});

// An open album regrouped elsewhere: its lineage decides. Split into several albums, it asks which one to open;
// one album it became opens at once; with none, Album Details closes back to the gallery's cards.
function loadRegroupedOpenAlbum(lineageAnswer) {
  const open = {
    album_id: 17,
    key: 'artist::old',
    request_key: 'artist::old',
    name: 'Old Album',
    preview_only: false,
    tracks: [{ path: 'one' }],
  };
  const urls = [];
  const { context } = loadHelper({
    initialAlbums: [open],
    onFetchAlbumDetails: async ({ url }) => {
      urls.push(url);
      if (!url.includes('resolve_lineage=1')) {
        return { ok: false, status: 404, json: async () => ({ ok: false, error: 'Album not found' }) };
      }
      return lineageAnswer;
    },
  });
  context.state.modalReleases = [open];
  context.state.modalReleaseIndex = 0;
  context.getTrackModalElements().overlay.hidden = false;
  const opened = [];
  context.openTrackModal = (album) => { opened.push(album); };
  const chooser = [];
  return { context, urls, opened, chooser };
}

test('an open album regrouped into several albums asks which one to open, and opens the chosen one', async () => {
  const releases = [
    { album_id: 31, album_key: 'artist::part one', name: 'Part One', year: '2001', track_count: 1 },
    { album_id: 32, album_key: 'artist::part two', name: 'Part Two', year: '2001', track_count: 1 },
  ];
  const run = loadRegroupedOpenAlbum({ ok: false, status: 409, json: async () => ({
    ok: false, resolution_kind: 'album_split', current_releases: releases }) });
  run.context.chooseCurrentAlbumRelease = async (choices, options) => {
    run.chooser.push({ choices, options, overlayHidden: run.context.getTrackModalElements().overlay.hidden });
    return choices[1];
  };

  assert.equal(await run.context.refreshOpenTrackModalAfterInventoryMutation(), true);

  assert.match(run.urls.at(-1), /album_id=17&resolve_lineage=1/);
  assert.equal(run.chooser.length, 1);
  assert.equal(run.chooser[0].options.title, 'Album regrouped');
  assert.equal(run.chooser[0].options.message,
    'This album was regrouped and is now split into 2 albums. Choose the one you want to open.');
  assert.equal(run.chooser[0].overlayHidden, true, 'the stale album closes before the choice');
  assert.deepEqual(run.opened.map((album) => [album.key, album.preview_only]), [['artist::part two', true]]);
  assert.deepEqual(run.context.showToastCalls, []);
});

test('FTC-ALBUM-DETAILS-029 a card opened after the regroup, its details still loading, is never asked which album to open', async () => {
  const releases = [{ album_id: 31, album_key: 'a::1', name: 'One' }, { album_id: 32, album_key: 'a::2', name: 'Two' }];
  const run = loadRegroupedOpenAlbum({ ok: false, status: 409, json: async () => ({
    ok: false, resolution_kind: 'album_split', current_releases: releases }) });
  run.context.chooseCurrentAlbumRelease = async () => { throw new Error('a gallery open never asks'); };
  // The stale card was clicked and its own details request is still out: that open gives way to the
  // refreshed gallery when it is answered.
  run.context.state.ui.pendingTrackModalLoadAlbumKey = 'artist::old';

  assert.equal(await run.context.refreshOpenTrackModalAfterInventoryMutation(), false);

  assert.ok(run.urls.every((url) => !url.includes('resolve_lineage=1')), 'no lineage is asked for');
  assert.deepEqual(run.opened, []);
  assert.deepEqual(run.context.showToastCalls, []);
});

// The stale card of a page that lost its status connection opens at once from details it loaded before the change:
// no request of its own is out. The page had not heard of the change when it opened, so it gives way too.
function openStaleCardAtOnce({ connectionLost }) {
  const open = {
    album_id: 17, key: 'artist::old', request_key: 'artist::old', name: 'Old Album', preview_only: false,
    tracks: [{ path: 'one' }],
  };
  const releases = [{ album_id: 31, album_key: 'a::1', name: 'One' }, { album_id: 32, album_key: 'a::2', name: 'Two' }];
  const urls = [];
  const { context } = loadHelper({
    initialAlbums: [open],
    onFetchAlbumDetails: async ({ url }) => {
      urls.push(url);
      return url.includes('resolve_lineage=1')
        ? { ok: false, status: 409, json: async () => ({ ok: false, resolution_kind: 'album_split', current_releases: releases }) }
        : { ok: false, status: 404, json: async () => ({ ok: false, error: 'Album not found' }) };
    },
  });
  const asked = [];
  context.chooseCurrentAlbumRelease = async (choices) => { asked.push(choices.length); return null; };
  context.state.status = { ...context.state.status, status_connection_lost: connectionLost };
  context.openTrackModal(open);
  assert.equal(context.getTrackModalElements().overlay.hidden, false, 'Album Details opened at once');
  assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, '', 'no request of its own is out');
  return { context, urls, asked };
}

test('FTC-ALBUM-DETAILS-029 a card opened at once while the status connection was lost is never asked which album to open', async () => {
  const run = openStaleCardAtOnce({ connectionLost: true });
  // The connection is back and the next status answer brings the change.
  run.context.state.status = { ...run.context.state.status, status_connection_lost: false };

  assert.equal(await run.context.refreshOpenTrackModalAfterInventoryMutation(), false);

  assert.deepEqual(run.asked, []);
  assert.ok(run.urls.every((url) => !url.includes('resolve_lineage=1')), 'no lineage is asked for');
  assert.equal(run.context.getTrackModalElements().overlay.hidden, true, 'it gives way to the gallery');
  assert.deepEqual(run.context.showToastCalls, []);
});

test('Album Details opened at once with the status connection up is asked which album to open', async () => {
  const run = openStaleCardAtOnce({ connectionLost: false });

  assert.equal(await run.context.refreshOpenTrackModalAfterInventoryMutation(), true);

  assert.deepEqual(run.asked, [2]);
});

test('closing the regroup chooser leaves Album Details closed on the refreshed gallery', async () => {
  const releases = [{ album_id: 31, album_key: 'a::1', name: 'One' }, { album_id: 32, album_key: 'a::2', name: 'Two' }];
  const run = loadRegroupedOpenAlbum({ ok: false, status: 409, json: async () => ({
    ok: false, resolution_kind: 'album_split', current_releases: releases }) });
  run.context.chooseCurrentAlbumRelease = async () => null;

  assert.equal(await run.context.refreshOpenTrackModalAfterInventoryMutation(), true);
  assert.equal(run.context.getTrackModalElements().overlay.hidden, true);
  assert.deepEqual(run.opened, []);
  assert.deepEqual(run.context.showToastCalls, []);
});

test('an open album that became one other album opens that album without asking', async () => {
  const successor = { album_id: 40, key: 'artist::merged', name: 'Merged', tracks: [{ path: 'one' }, { path: 'two' }] };
  const run = loadRegroupedOpenAlbum({ ok: true, status: 200, json: async () => ({ ok: true, album: successor }) });
  run.context.chooseCurrentAlbumRelease = async () => { throw new Error('a single successor never asks'); };

  assert.equal(await run.context.refreshOpenTrackModalAfterInventoryMutation(), true);
  assert.deepEqual(run.opened.map((album) => album.key), ['artist::merged']);
  assert.deepEqual(run.context.showToastCalls, []);
});

test('inventory refresh closes Album Details when the open album is gone with no album it became', async () => {
  const run = loadRegroupedOpenAlbum({ ok: false, status: 404, json: async () => ({ ok: false, error: 'Album not found' }) });
  run.context.chooseCurrentAlbumRelease = async () => { throw new Error('nothing to choose'); };

  assert.equal(await run.context.refreshOpenTrackModalAfterInventoryMutation(), true);
  assert.equal(run.context.getTrackModalElements().overlay.hidden, true);
  assert.deepEqual(run.opened, []);
  assert.deepEqual(run.context.showToastCalls.map(({ message }) => message), [
    'This album changed—choose it again in the gallery.',
  ]);
});

test('this session keeps its edited album rendered during inventory refresh', async () => {
  const selected = {
    album_id: 93,
    key: 'artist::album::year::2004',
    request_key: 'artist::album::year::2004',
    name: 'Album',
    year: 2004,
    preview_only: false,
    tracks: [{ path: 'one', title: 'Edited track' }],
  };
  let resolveRefresh = null;
  const responses = [{
    ok: true,
    status: 200,
    json: () => Promise.resolve({ ok: true, album: selected }),
  }];
  const { context } = loadHelper({
    onFetchAlbumDetails: () => responses.shift() || new Promise((resolve) => {
      resolveRefresh = resolve;
    }),
  });

  const card = { ...selected, preview_only: true, tracks: [] };
  context.rememberLocallyEditedAlbum(card);
  context.openTrackModal(card);
  await flushMicrotasks();

  const elements = context.getTrackModalElements();
  const renderedRows = elements.list.innerHTML;
  context.refreshOpenTrackModalVersionState = () => {};
  const refresh = context.refreshOpenTrackModalAfterInventoryMutation();
  assert.equal(elements.list.innerHTML, renderedRows);
  assert.doesNotMatch(context.fetchCalls[1].url, /resolve_lineage=1/);
  resolveRefresh({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, album: selected }),
  });
  assert.equal(await refresh, true);
});

test('a card rendered before an inventory mutation reloads its exact identity without the split chooser', () => {
  const staleRenderedAlbum = {
    album_id: 17,
    key: 'artist::original',
    name: 'Original Album',
    album_artist: 'Artist',
    preview_only: true,
    track_count_preview: 9,
    identity_revision: 7,
  };
  const currentIndexedAlbum = {
    ...staleRenderedAlbum,
    track_count_preview: 4,
    identity_revision: 8,
  };
  const { context } = loadHelper({
    initialAlbums: [currentIndexedAlbum],
    inventoryMutationRevision: 8,
    onFetchAlbumDetails: () => ({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        ok: false,
        error: 'This album was split—choose the current release',
        resolution_kind: 'album_split',
        current_releases: [],
      }),
    }),
  });
  const staleButton = new context.HTMLElement('stale-card');
  staleButton.setAttribute('data-album-key', staleRenderedAlbum.key);
  staleButton.setAttribute('data-album', JSON.stringify(staleRenderedAlbum));

  assert.equal(context.openTrackModalForButton(staleButton), true);
  assert.equal(
    context.fetchCalls[0].url,
    '/album-details?album_key=artist%3A%3Aoriginal&album_id=17',
  );
});

test('an unstamped preview card does not claim stale lineage', () => {
  const album = {
    album_id: 17,
    key: 'artist::current',
    name: 'Current Album',
    album_artist: 'Artist',
    preview_only: true,
    identity_revision: null,
  };
  const { context } = loadHelper({
    initialAlbums: [album],
    inventoryMutationRevision: 8,
  });
  const button = new context.HTMLElement('unstamped-card');
  button.setAttribute('data-album-key', album.key);
  button.setAttribute('data-album', JSON.stringify(album));

  assert.equal(context.openTrackModalForButton(button), true);
  assert.equal(
    context.fetchCalls[0].url,
    '/album-details?album_key=artist%3A%3Acurrent&album_id=17',
  );
});

// Owner 2026-12-07: the card Album Details was opened from keeps its hover frame until it closes.
test('Album Details opened from a gallery card frames that card until it closes', () => {
  const album = { key: 'artist::framed', name: 'Framed', album_artist: 'Artist', preview_only: true };
  const { context } = loadHelper({ initialAlbums: [album], onFetchAlbumDetails: () => new Promise(() => {}) });
  const surfaces = [];
  context.setAlbumCardSurface = (surface, key = '') => surfaces.push([surface, key]);
  const card = new context.HTMLElement('card');
  card.setAttribute('data-gallery-card-key', 'artist::framed-card');
  const button = new context.HTMLElement('card-trigger');
  button.setAttribute('data-album-key', album.key);
  button.setAttribute('data-album', JSON.stringify(album));
  button.closest = (selector) => (selector === '.album-card' ? card : null);

  assert.equal(context.openTrackModalForButton(button), true);
  assert.deepEqual(surfaces, [['album-details', 'artist::framed-card']]);
  // Switching an edition or a refresh after a save keeps the card it was opened from framed.
  context.openTrackModal({ ...album, key: 'artist::framed-edition' });
  assert.deepEqual(surfaces, [['album-details', 'artist::framed-card']]);
  context.closeTrackModal();
  assert.deepEqual(surfaces.at(-1), ['album-details', '']);
  // Opened from anywhere but a gallery card, Album Details frames no card.
  context.openTrackModal(album);
  assert.deepEqual(surfaces.at(-1), ['album-details', '']);
});

test('a stale card bypasses current hydrated details and reloads its exact identity', () => {
  const staleRenderedAlbum = {
    album_id: 17,
    key: 'artist::original',
    name: 'Original Album',
    album_artist: 'Artist',
    preview_only: true,
    identity_revision: 7,
  };
  const currentHydratedAlbum = {
    ...staleRenderedAlbum,
    preview_only: false,
    identity_revision: 8,
    tracks: [{ path: 'C:\\Music\\Artist\\Original Album\\01 Current.flac' }],
  };
  const { context } = loadHelper({
    initialAlbums: [staleRenderedAlbum],
    inventoryMutationRevision: 8,
  });
  context.cacheHydratedTrackModalAlbum(staleRenderedAlbum.key, currentHydratedAlbum);
  const button = new context.HTMLElement('stale-cached-card');
  button.setAttribute('data-album-key', staleRenderedAlbum.key);
  button.setAttribute('data-album', JSON.stringify(staleRenderedAlbum));

  assert.equal(context.openTrackModalForButton(button), true);
  assert.equal(context.fetchCalls.length, 1);
  assert.equal(context.fetchCalls[0].url, '/album-details?album_key=artist%3A%3Aoriginal&album_id=17');
});

test('Album Details retries by key when an older server rejects album_id', async () => {
  const album = {
    album_id: 419232,
    key: 'начало века и хелависа::чартова дюжина',
    name: 'Чартова Дюжина',
    tracks: [{ path: 'N:/Music/Начало Века/Чартова Дюжина.mp3' }],
  };
  const { context } = loadHelper({
    onFetchAlbumDetails: ({ url }) => url.includes('album_id=')
      ? {
        ok: false,
        status: 400,
        json: () => Promise.resolve({
          ok: false,
          error: 'Unsupported album-details query parameter',
          unsupported_parameters: ['album_id'],
        }),
      }
      : {
        ok: true,
        status: 200,
        json: () => Promise.resolve({ ok: true, album }),
      },
  });

  context.openTrackModal({ ...album, preview_only: true, tracks: [] });
  await flushMicrotasks();

  assert.deepEqual(
    context.fetchCalls.map((call) => call.url),
    [
      '/album-details?album_key=%D0%BD%D0%B0%D1%87%D0%B0%D0%BB%D0%BE%20%D0%B2%D0%B5%D0%BA%D0%B0%20%D0%B8%20%D1%85%D0%B5%D0%BB%D0%B0%D0%B2%D0%B8%D1%81%D0%B0%3A%3A%D1%87%D0%B0%D1%80%D1%82%D0%BE%D0%B2%D0%B0%20%D0%B4%D1%8E%D0%B6%D0%B8%D0%BD%D0%B0&album_id=419232',
      '/album-details?album_key=%D0%BD%D0%B0%D1%87%D0%B0%D0%BB%D0%BE%20%D0%B2%D0%B5%D0%BA%D0%B0%20%D0%B8%20%D1%85%D0%B5%D0%BB%D0%B0%D0%B2%D0%B8%D1%81%D0%B0%3A%3A%D1%87%D0%B0%D1%80%D1%82%D0%BE%D0%B2%D0%B0%20%D0%B4%D1%8E%D0%B6%D0%B8%D0%BD%D0%B0',
    ],
  );
  assert.equal(context.renderTrackModalReleaseCalls.at(-1), album.key);
  assert.equal(context.showToastCalls.length, 0);
});

test('a superseded Album Details response cannot replace the newer album', async () => {
  const responses = new Map();
  const previews = [
    { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
    { key: 'beta', name: 'Album Beta', preview_only: true, tracks: [] },
  ];
  const { context } = loadHelper({
    initialAlbums: previews,
    onFetchAlbumDetails: ({ url }) => new Promise((resolve) => {
      responses.set(decodeURIComponent(url).includes('beta') ? 'beta' : 'alpha', resolve);
    }),
  });

  context.openTrackModal(previews[0]);
  context.openTrackModal(previews[1]);

  responses.get('beta')({
    ok: true,
    status: 200,
    json: async () => ({
      ok: true,
      album: { key: 'beta', name: 'Album Beta', tracks: [{ path: 'beta.flac' }] },
    }),
  });
  await flushMicrotasks();
  const betaRenderCount = context.renderTrackModalReleaseCalls.length;
  const betaReleaseKeys = context.state.modalReleases.map((album) => album.key);

  responses.get('alpha')({
    ok: true,
    status: 200,
    json: async () => ({
      ok: true,
      album: { key: 'alpha', name: 'Album Alpha', tracks: [{ path: 'alpha.flac' }] },
    }),
  });
  await flushMicrotasks();

  assert.equal(context.getTrackModalElements().title.textContent, 'Album Beta');
  assert.deepEqual(context.state.modalReleases.map((album) => album.key), betaReleaseKeys);
  assert.equal(context.renderTrackModalReleaseCalls.length, betaRenderCount);
  assert.equal(context.renderTrackModalReleaseCalls.at(-1), 'beta');
});

test('player Album Details takes foreground without closing Settings or its draft', () => {
  const { context, trackModal, utilityModal, documentListeners } = loadHelper({ utilityLoaded: true });
  const draft = { title: 'Unsaved appearance' };
  context.state.utility.appearanceDraft = draft;
  utilityModal.hidden = false;
  context.attachModalEvents();
  context.openTrackModal({ key: 'alpha', name: 'Album Alpha', tracks: [] }, {
    coverLightboxGallery: false, foreground: true,
  });
  assert.equal(trackModal.hidden, false);
  assert.equal(trackModal.classList.contains('is-above-settings'), true);
  assert.equal(utilityModal.hidden, false);
  assert.equal(context.state.utility.appearanceDraft, draft);
  const keydown = documentListeners.get('keydown')[0];
  keydown({ key: 'Escape', defaultPrevented: true });
  assert.equal(trackModal.hidden, false, 'a consumed Escape leaves the foreground dialog open');
  keydown({ key: 'Escape' });
  assert.equal(trackModal.hidden, true);
  assert.equal(trackModal.classList.contains('is-above-settings'), false);
  assert.equal(context.closeUtilityModalCalls, 0);
  assert.equal(utilityModal.hidden, false);
  assert.equal(context.state.utility.appearanceDraft, draft);
  assert.equal(context.document.body.classList.contains('modal-open'), true);
  context.openTrackModal({ key: 'alpha', name: 'Album Alpha', tracks: [] });
  assert.equal(trackModal.classList.contains('is-above-settings'), false);
  assert.equal(context.state.ui.trackModalCoverLightboxGallery, true);
});

test('Settings reopening stays above a player details request that hydrates later', async () => {
  let resolveDetails;
  const preview = { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] };
  const { context, trackModal, utilityModal } = loadHelper({
    initialAlbums: [preview], utilityLoaded: true,
    onFetchAlbumDetails: () => new Promise(resolve => { resolveDetails = resolve; }),
  });
  utilityModal.hidden = false;
  context.openTrackModal(preview, { coverLightboxGallery: false, foreground: true });
  assert.equal(trackModal.classList.contains('is-above-settings'), true);
  const utilityPath = path.join(path.dirname(helperPath), 'utility-loaders-and-cover-lookup.js');
  vm.runInContext(fs.readFileSync(utilityPath, 'utf8'), context, { filename: utilityPath });
  context.deferActiveStartupViewForUtilityModal = () => {};
  context.renderUtilityModalContent = () => {};
  context.openUtilityModal({ resetSearch: false, resetSelection: false, forceLoad: false });
  assert.equal(trackModal.classList.contains('is-above-settings'), false);
  resolveDetails({ ok: true, status: 200, json: async () => ({
    ok: true, album: { ...preview, preview_only: false, tracks: [{ path: 'track.flac' }] },
  }) });
  await flushMicrotasks();
  assert.equal(trackModal.hidden, false);
  assert.equal(trackModal.classList.contains('is-above-settings'), false,
    'late detail hydration cannot take foreground back from Settings');
  assert.equal(utilityModal.hidden, false);
  assert.equal(context.state.ui.trackModalCoverLightboxGallery, false);
});

function lightboxFocusHarness() {
  const result = loadHelper();
  const { context, lightboxOverlay } = result;
  const close = new FakeHtmlElement('image-lightbox-close');
  const next = new FakeHtmlElement('image-lightbox-next');
  const trigger = new FakeHtmlElement('settings-artwork');
  for (const element of [close, next, trigger]) {
    element.hidden = false;
    element.disabled = false;
    element.isConnected = true;
    element.tabIndex = 0;
    element.focus = () => { context.document.activeElement = element; };
    element.getClientRects = () => [{}];
  }
  context.document.activeElement = trigger;
  context.document.removeEventListener = (type, listener) => {
    result.documentListeners.set(type, (result.documentListeners.get(type) || []).filter(item => item !== listener));
  };
  const getLightboxElements = context.getLightboxElements;
  context.getLightboxElements = () => ({ ...getLightboxElements(), close, next });
  lightboxOverlay.querySelectorAll = () => [next, close];
  lightboxOverlay.contains = (element) => [close, next].includes(element);
  context.attachModalEvents();
  const keydown = (properties) => {
    let prevented = false;
    const event = { target: context.document.activeElement, ...properties, preventDefault() { prevented = true; }, stopPropagation() {} };
    for (const listener of result.documentListeners.get('keydown') || []) listener(event);
    return prevented;
  };
  return { ...result, close, next, trigger, keydown };
}

test('mobile artwork owns one history entry and Back closes only the lightbox', () => {
  const { context, lightboxOverlay } = lightboxFocusHarness();
  context.usesMobilePageLayout = () => true;
  const parent = { mobilePages: [{ kind: 'album', albumKey: 'album-a' }] };
  const history = { state: parent, pushes: 0, backs: 0,
    pushState(value) { this.state = value; this.pushes += 1; },
    back() { this.backs += 1; },
  };
  context.window = { history };
  context.openImageLightbox('/cover.png', 'Cover');
  assert.equal(history.pushes, 1);
  assert.deepEqual(history.state.mobilePages, parent.mobilePages);
  context.openImageLightbox('/other.png', 'Other');
  assert.equal(history.pushes, 1);
  context.closeImageLightbox();
  assert.equal(history.backs, 1);
  history.state = parent;
  assert.equal(context.handleImageLightboxPopState(), true);
  assert.equal(lightboxOverlay.hidden, true);
  assert.equal(history.backs, 1);
  assert.equal(context.handleImageLightboxPopState(), false);
});

test('mobile artwork swipe changes albums once and ignores vertical, pinch and zoom gestures', () => {
  const { context, lightboxOverlay } = lightboxFocusHarness();
  context.usesMobilePageLayout = () => true;
  context.openImageLightbox('/cover.png', 'Cover');
  const swipe = (start, end, zoom = 1) => {
    context.state.lightbox.zoom = zoom;
    lightboxOverlay.dispatchEvent('touchstart', { touches: start });
    lightboxOverlay.dispatchEvent('touchend', { touches: [], changedTouches: [end] });
  };
  const point = (clientX, clientY) => ({ clientX, clientY });
  swipe([point(200, 100)], point(100, 105));
  swipe([point(100, 100)], point(200, 105));
  swipe([point(100, 100)], point(105, 200));
  swipe([point(100, 100)], point(110, 100));
  swipe([point(100, 100), point(200, 100)], point(200, 100));
  swipe([point(100, 100)], point(200, 100), 2);
  assert.deepEqual(context.stepLightboxCalls, [1, -1]);
});

test('S05 opening artwork focuses lightbox Close and closing restores its original trigger', () => {
  const { context, close, trigger } = lightboxFocusHarness();
  context.openImageLightbox('/cover.png', 'Test artwork');
  assert.equal(context.document.activeElement, close);
  context.closeImageLightbox();
  assert.equal(context.document.activeElement, trigger);
});

test('S05 Tab goes to the one round of the open windows, whichever of them is open', () => {
  const { context, keydown } = lightboxFocusHarness();
  const pressed = [];
  context.keepTabInWindow = event => { pressed.push(Boolean(event.shiftKey)); event.preventDefault(); };
  assert.equal(keydown({ key: 'Tab' }), true, 'also without a full-size cover');
  context.openImageLightbox('/cover.png', 'Test artwork');
  assert.equal(keydown({ key: 'Tab', shiftKey: true }), true);
  assert.deepEqual(pressed, [false, true]);
});

test('S05 closing artwork never restores focus to a detached trigger', () => {
  const { context, close, trigger } = lightboxFocusHarness();
  context.openImageLightbox('/cover.png', 'Test artwork');
  trigger.isConnected = false;
  trigger.focus = () => { assert.fail('detached artwork trigger cannot receive focus'); };
  assert.doesNotThrow(() => context.closeImageLightbox());
  assert.equal(context.document.activeElement, close);
});

test('S04 closing artwork restores focus to one equivalent replacement trigger', () => {
  const { context, trigger } = lightboxFocusHarness();
  const replacement = new FakeHtmlElement('replacement-settings-artwork');
  for (const element of [trigger, replacement]) {
    element.setAttribute('data-open-lightbox', '1');
    element.setAttribute('data-cover-src', '/cover.png');
    element.setAttribute('data-cover-alt', 'Test artwork');
  }
  replacement.isConnected = true;
  replacement.hidden = false;
  replacement.focus = () => { context.document.activeElement = replacement; };
  context.document.querySelectorAll = (selector) => (
    selector === '[data-open-lightbox="1"]' ? [replacement] : []
  );

  context.openImageLightbox('/cover.png', 'Test artwork');
  trigger.isConnected = false;
  trigger.focus = () => { assert.fail('detached artwork trigger cannot receive focus'); };
  context.closeImageLightbox();

  assert.equal(context.document.activeElement, replacement);
});

test('S04 closing artwork does not restore focus to a hidden replacement trigger', () => {
  const { context, close, trigger } = lightboxFocusHarness();
  const replacement = new FakeHtmlElement('hidden-settings-artwork');
  for (const element of [trigger, replacement]) {
    element.setAttribute('data-open-lightbox', '1');
    element.setAttribute('data-cover-src', '/cover.png');
    element.setAttribute('data-cover-alt', 'Test artwork');
  }
  replacement.isConnected = true;
  replacement.focus = () => { context.document.activeElement = replacement; };
  context.document.querySelectorAll = (selector) => (
    selector === '[data-open-lightbox="1"]' ? [replacement] : []
  );

  context.openImageLightbox('/cover.png', 'Test artwork');
  trigger.isConnected = false;
  context.closeImageLightbox();

  assert.equal(context.document.activeElement, close);
});

test('S04 closing artwork does not restore focus to a visually hidden replacement trigger', () => {
  const { context, close, trigger } = lightboxFocusHarness();
  const replacement = new FakeHtmlElement('visually-hidden-settings-artwork');
  for (const element of [trigger, replacement]) {
    element.setAttribute('data-open-lightbox', '1');
    element.setAttribute('data-cover-src', '/cover.png');
    element.setAttribute('data-cover-alt', 'Test artwork');
  }
  replacement.isConnected = true;
  replacement.hidden = false;
  replacement.focus = () => { context.document.activeElement = replacement; };
  context.document.querySelectorAll = (selector) => (
    selector === '[data-open-lightbox="1"]' ? [replacement] : []
  );
  const getComputedStyle = context.getComputedStyle;
  context.getComputedStyle = (element) => (
    element === replacement ? { visibility: 'hidden' } : getComputedStyle(element)
  );

  context.openImageLightbox('/cover.png', 'Test artwork');
  trigger.isConnected = false;
  context.closeImageLightbox();

  assert.equal(context.document.activeElement, close);
});

async function flushAlbumDetailsHydration() {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

function createCoverSuspensionHarness(initialTokens = []) {
  const activeTokens = new Set(initialTokens);
  let nextToken = initialTokens.reduce((maximum, token) => Math.max(maximum, Number(token) || 0), 0);
  const calls = {
    suspend: 0,
    resume: 0,
    acquired: [],
    released: [],
  };
  return {
    activeTokens,
    calls,
    virtualGrid: {
      suspendSelectedArtistCoverLoadsForUserAction() {
        nextToken += 1;
        if (!activeTokens.size) calls.suspend += 1;
        activeTokens.add(nextToken);
        calls.acquired.push(nextToken);
        return nextToken;
      },
      resumeSelectedArtistCoverLoadsAfterUserAction(token) {
        const normalizedToken = Number(token);
        if (!activeTokens.delete(normalizedToken)) return false;
        calls.released.push(normalizedToken);
        if (!activeTokens.size) calls.resume += 1;
        return true;
      },
    },
  };
}

for (const speculative of [false, true]) {
  test(`in-flight ${speculative ? 'speculative' : 'foreground'} details cannot publish across inventory revisions`, async () => {
    const preview = { key: 'revision-album', request_key: 'revision-album', name: 'Revision Album', preview_only: true, tracks: [] };
    const stale = { ...preview, preview_only: false, tracks: [{ path: 'one', title: 'Old title' }] };
    const fresh = { ...stale, tracks: [{ path: 'one', title: 'Fresh title' }] };
    const responses = [];
    const { context } = loadHelper({
      initialAlbums: [preview], inventoryMutationRevision: 7,
      onFetchAlbumDetails: () => new Promise(resolve => responses.push(resolve)),
    });
    const pending = context.loadTrackModalAlbumDetails(preview.key, { speculative });
    context.state.status.inventory_mutation_revision = 8;
    context.invalidateAllHydratedTrackModalAlbumDetails();
    responses[0]({ ok: true, status: 200, json: async () => ({ ok: true, album: stale }) });
    await flushMicrotasks();
    assert.notEqual(context.state.gallery.albumIndex.get(preview.key), stale);
    assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), null);
    const freshLoad = context.loadTrackModalAlbumDetails(preview.key);
    assert.equal(responses.length, 2, 'a request captured under the new revision must run');
    responses[1]({ ok: true, status: 200, json: async () => ({ ok: true, album: fresh }) });
    assert.equal(await freshLoad, fresh);
    assert.equal(await pending, fresh, 'the original caller also receives current details');
    assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), fresh);
    assert.equal(context.state.gallery.albumIndex.get(preview.key), fresh);
  });
}

// FTC-TAGS-009/020: a save's own view arrives before the status poll reports that save's revision. Details
// fetched after that view already hold the save; the poll must not drop them, or the next merge into that
// album shows only the moved tracks until the server answers.
test('details fetched after the applied view of a revision survive the status poll that reports it', async () => {
  const preview = { key: 'merge-target', request_key: 'merge-target', name: 'Merge Target', preview_only: true, tracks: [] };
  const hydrated = { ...preview, preview_only: false, tracks: [{ path: 'one', title: 'One' }, { path: 'two', title: 'Two' }] };
  const older = { key: 'older-album', request_key: 'older-album', name: 'Older Album', preview_only: false, tracks: [{ path: 'three', title: 'Three' }] };
  const { context } = loadHelper({
    initialAlbums: [preview, { ...older, preview_only: true, tracks: [] }], inventoryMutationRevision: 1,
    onFetchAlbumDetails: ({ url }) => ({
      ok: true, status: 200, json: async () => ({ ok: true, album: String(url).includes(older.key) ? older : hydrated }),
    }),
  });
  await context.loadTrackModalAlbumDetails(older.key);
  context.state.ui.appliedViewInventoryMutationRevision = 2;
  assert.equal(await context.loadTrackModalAlbumDetails(preview.key), hydrated);

  context.state.status.inventory_mutation_revision = 2;
  context.invalidateAllHydratedTrackModalAlbumDetails(2);

  assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), hydrated);
  assert.equal(context.getCachedHydratedTrackModalAlbum(older.key), null, 'details from before revision 2 are dropped');
});

// A live ratings change names its albums (a save that renames an album moves its ratings to the new key).
test('a ratings change drops only the albums it names, unless fetched at or after the revision announced with it', async () => {
  const album = (key) => ({ key, request_key: key, name: key, preview_only: false, tracks: [{ path: `${key}.flac`, title: key }] });
  const named = album('rated');
  const other = album('other');
  const { context } = loadHelper({ initialAlbums: [], inventoryMutationRevision: 5 });
  context.cacheHydratedTrackModalAlbum(named.key, named);
  context.cacheHydratedTrackModalAlbum(other.key, other);

  assert.equal(context.invalidateAllHydratedTrackModalAlbumDetails(5, [named.key]), 0,
    'details fetched at the revision the save announced already hold its ratings move');
  assert.equal(context.invalidateAllHydratedTrackModalAlbumDetails(0, [named.key]), 1);
  assert.equal(context.getCachedHydratedTrackModalAlbum(named.key), null, 'a ratings change alone drops the named album');
  assert.equal(context.getCachedHydratedTrackModalAlbum(other.key), other, 'and no other');
});

// FTC-TAGS-009 (instrumented hosted run 46274284252): an older copy of the same album was still cached when its
// current details arrived. Dropping the older copy at the status poll followed the album's key to the current
// copy and dropped it too, so the next merge into that album showed only the moved track.
test('dropping an older copy of an album keeps the current details cached under the same key', async () => {
  const preview = { key: 'merge-target', request_key: 'merge-target', name: 'Merge Target', preview_only: true, tracks: [] };
  const older = { ...preview, preview_only: false, tracks: [{ path: 'one', title: 'One' }] };
  const current = { ...preview, preview_only: false, tracks: [{ path: 'one', title: 'One' }, { path: 'two', title: 'Two' }] };
  const { context } = loadHelper({
    initialAlbums: [preview], inventoryMutationRevision: 1,
    onFetchAlbumDetails: () => ({ ok: true, status: 200, json: async () => ({ ok: true, album: current }) }),
  });
  // A save's candidate cached under the album's key and the key of the album it came from.
  context.cacheHydratedTrackModalAlbum('source-album', older);
  context.state.ui.appliedViewInventoryMutationRevision = 2;
  context.cacheHydratedTrackModalAlbum(preview.key, current);

  context.state.status.inventory_mutation_revision = 2;
  assert.equal(context.invalidateAllHydratedTrackModalAlbumDetails(2), 1, 'only the older copy is dropped');

  assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), current);
});

test('inventory mutation refresh rehydrates the album that is still open', async () => {
  const stale = {
    key: 'watcher-album',
    request_key: 'watcher-album',
    name: 'Watcher Album',
    preview_only: false,
    tracks: [{ path: 'one', title: 'Old title' }],
  };
  const fresh = {
    ...stale,
    tracks: [{ path: 'one', title: 'Watcher Retagged Signal' }],
  };
  const { context } = loadHelper({
    initialAlbums: [stale],
    inventoryMutationRevision: 8,
    onFetchAlbumDetails: async () => ({
      ok: true,
      status: 200,
      json: async () => ({ ok: true, album: fresh }),
    }),
  });
  context.state.modalReleases = [stale];
  context.state.modalReleaseIndex = 0;
  context.getTrackModalElements().overlay.hidden = false;
  const refreshed = [];
  context.refreshOpenTrackModalVersionState = (albumKey, album) => {
    refreshed.push({ albumKey, album });
  };

  assert.equal(await context.refreshOpenTrackModalAfterInventoryMutation(), true);
  assert.deepEqual(refreshed, [{ albumKey: 'watcher-album', album: fresh }]);
});

test('inventory mutation refresh keeps rows until fresh details replace them', async () => {
  const stale = {
    key: 'watcher-album',
    request_key: 'watcher-album',
    name: 'Watcher Album',
    preview_only: false,
    tracks: [{ path: 'one', title: 'Old title' }],
  };
  const fresh = {
    ...stale,
    tracks: [{ path: 'one', title: 'Fresh title' }],
  };
  let resolveResponse = null;
  const { context } = loadHelper({
    initialAlbums: [stale],
    inventoryMutationRevision: 8,
    onFetchAlbumDetails: () => new Promise((resolve) => {
      resolveResponse = resolve;
    }),
  });
  context.state.modalReleases = [stale];
  context.state.modalReleaseIndex = 0;
  const elements = context.getTrackModalElements();
  elements.overlay.hidden = false;
  elements.list.innerHTML = '<li>Old title</li>';
  let rendered = null;
  context.refreshOpenTrackModalVersionState = (_key, album) => { rendered = album; };

  const refresh = context.refreshOpenTrackModalAfterInventoryMutation();

  assert.doesNotMatch(elements.list.innerHTML, /track-modal-loading-row/);
  assert.match(elements.list.innerHTML, /Old title/);
  resolveResponse({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, album: fresh }),
  });
  assert.equal(await refresh, true);
  assert.equal(rendered.tracks[0].title, 'Fresh title');
});

test('inventory mutation refresh keeps rows and title of an album this session edited', async () => {
  const edited = {
    key: 'edited-album',
    request_key: 'edited-album',
    name: 'Edited Album',
    preview_only: false,
    tracks: [{ path: 'one', title: 'Optimistic title' }],
  };
  let resolveResponse = null;
  const { context } = loadHelper({
    initialAlbums: [edited],
    inventoryMutationRevision: 8,
    onFetchAlbumDetails: () => new Promise((resolve) => {
      resolveResponse = resolve;
    }),
  });
  context.state.modalReleases = [edited];
  context.state.modalReleaseIndex = 0;
  const elements = context.getTrackModalElements();
  elements.overlay.hidden = false;
  elements.title.textContent = 'Artist - Edited Album';
  elements.subtitle.textContent = '1 track';
  elements.list.innerHTML = '<li>Optimistic title</li>';
  const refreshed = [];
  context.refreshOpenTrackModalVersionState = (albumKey, album) => {
    refreshed.push({ albumKey, album });
  };
  context.rememberLocallyEditedAlbum(edited);

  const refresh = context.refreshOpenTrackModalAfterInventoryMutation();

  assert.equal(elements.list.innerHTML, '<li>Optimistic title</li>');
  assert.equal(elements.title.textContent, 'Artist - Edited Album');
  assert.equal(elements.subtitle.textContent, '1 track');
  resolveResponse({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, album: edited }),
  });
  assert.equal(await refresh, true);
  assert.deepEqual(refreshed, [{ albumKey: 'edited-album', album: edited }]);
});

test('inventory mutation refresh follows a cached stale child to its merged release', async () => {
  const staleChild = {
    album_id: 17,
    key: 'artist::current-release-a',
    request_key: 'artist::current-release-a',
    name: 'Current Release A',
    album_artist: 'Artist',
    year: 2026,
    preview_only: false,
    tracks: [{ path: 'one', title: 'Track One' }],
  };
  const mergedRelease = {
    album_id: 9,
    key: 'artist::two-track-rarity-fixture',
    request_key: 'artist::two-track-rarity-fixture',
    name: 'Two Track Rarity Fixture',
    album_artist: 'Artist',
    year: 2026,
    preview_only: false,
    tracks: [{ path: 'one', title: 'Track One' }],
  };
  const { context } = loadHelper({
    initialAlbums: [staleChild],
    inventoryMutationRevision: 13,
    onFetchAlbumDetails: async () => ({
      ok: true,
      status: 200,
      json: async () => ({ ok: true, album: mergedRelease }),
    }),
  });
  context.cacheHydratedTrackModalAlbum(staleChild.key, staleChild);
  context.state.modalReleases = [staleChild];
  context.state.modalReleaseIndex = 0;
  context.getTrackModalElements().overlay.hidden = false;
  const refreshed = [];
  context.refreshOpenTrackModalVersionState = (albumKey, album) => {
    refreshed.push({ albumKey, album });
  };

  assert.equal(await context.refreshOpenTrackModalAfterInventoryMutation(), true);
  assert.equal(context.fetchCalls.length, 1, 'canonical refresh must bypass stale hydrated details');
  assert.match(
    context.fetchCalls[0].url,
    /album_key=artist%3A%3Acurrent-release-a&album_id=17/,
  );
  assert.deepEqual(refreshed, [{ albumKey: staleChild.key, album: mergedRelease }]);
});

test('inventory mutation refresh does not reuse an in-flight stale child after merge', async () => {
  const staleChild = {
    album_id: 17,
    key: 'artist::current-release-a',
    request_key: 'artist::current-release-a',
    name: 'Current Release A',
    album_artist: 'Artist',
    year: 2026,
    preview_only: false,
    tracks: [{ path: 'one', title: 'Track One' }],
  };
  const mergedRelease = {
    album_id: 9,
    key: 'artist::two-track-rarity-fixture',
    request_key: 'artist::two-track-rarity-fixture',
    name: 'Two Track Rarity Fixture',
    album_artist: 'Artist',
    year: 2026,
    preview_only: false,
    tracks: [{ path: 'one', title: 'Track One' }],
  };
  const responseResolvers = [];
  const { context } = loadHelper({
    initialAlbums: [staleChild],
    inventoryMutationRevision: 12,
    onFetchAlbumDetails: async () => new Promise((resolve) => responseResolvers.push(resolve)),
  });
  context.state.modalReleases = [staleChild];
  context.state.modalReleaseIndex = 0;
  context.getTrackModalElements().overlay.hidden = false;
  const refreshed = [];
  context.refreshOpenTrackModalVersionState = (albumKey, album) => {
    refreshed.push({ albumKey, album });
  };

  const staleLoad = context.loadTrackModalAlbumDetails(staleChild.key, { albumId: 17 });
  context.state.status.inventory_mutation_revision = 13;
  const canonicalRefresh = context.refreshOpenTrackModalAfterInventoryMutation();
  responseResolvers[0]({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, album: staleChild }),
  });
  await flushAlbumDetailsHydration();
  if (responseResolvers[1]) {
    responseResolvers[1]({
      ok: true,
      status: 200,
      json: async () => ({ ok: true, album: mergedRelease }),
    });
  }

  assert.equal(await staleLoad, mergedRelease);
  assert.equal(await canonicalRefresh, true);
  assert.equal(context.fetchCalls.length, 2);
  assert.deepEqual(refreshed, [{ albumKey: staleChild.key, album: mergedRelease }]);
});

test('inventory mutation refresh of a gallery-opened album never renders a split chooser', async () => {
  const stale = {
    album_id: 17,
    key: 'artist::old',
    request_key: 'artist::old',
    name: 'Old Album',
    preview_only: false,
    tracks: [{ path: 'one' }, { path: 'two' }],
  };
  const choices = [
    { album_id: 92, album_key: 'artist::left', name: 'Left Album', track_count: 1 },
    { album_id: 93, album_key: 'artist::right', name: 'Right Album', track_count: 1 },
  ];
  const { context } = loadHelper({
    initialAlbums: [stale],
    inventoryMutationRevision: 8,
    onFetchAlbumDetails: async () => ({
      ok: false,
      status: 409,
      json: async () => ({
        ok: false,
        error: 'This album was split—choose the current release',
        resolution_kind: 'album_split',
        current_releases: choices,
      }),
    }),
  });
  context.cacheHydratedTrackModalAlbum(stale.key, stale);
  context.state.modalReleases = [stale];
  context.state.modalReleaseIndex = 0;
  context.getTrackModalElements().overlay.hidden = false;

  await assert.rejects(
    context.refreshOpenTrackModalAfterInventoryMutation(),
    /This album was split/,
  );
  assert.doesNotMatch(context.fetchCalls[0].url, /resolve_lineage=1/);
  assert.doesNotMatch(String(context.getTrackModalElements().list.innerHTML || ''), /data-track-modal-current-release/);
});

test('in-flight details preserve an optimistic owner across inventory revisions until settlement', async () => {
  const preview = { key: 'owned-album', name: 'Owned Album', preview_only: true, tracks: [] };
  const stale = { ...preview, preview_only: false, tracks: [{ path: 'removed' }, { path: 'retained' }] };
  const optimistic = { ...stale, tracks: [{ path: 'retained' }] };
  const claim = { generation: 1 };
  const responses = [];
  const { context } = loadHelper({ initialAlbums: [preview], inventoryMutationRevision: 7,
    activeTagEditMutationClaim: claim,
    onFetchAlbumDetails: () => new Promise(resolve => responses.push(resolve)),
  });
  const pending = context.loadTrackModalAlbumDetails(preview.key);
  context.cacheHydratedTrackModalAlbum(preview.key, optimistic, { tagEditMutationClaim: claim });
  context.state.status.inventory_mutation_revision = 8;
  context.invalidateAllHydratedTrackModalAlbumDetails();
  responses[0]({ ok: true, status: 200, json: async () => ({ ok: true, album: stale }) });
  assert.equal(await pending, optimistic);
  assert.equal(context.state.gallery.albumIndex.get(preview.key), optimistic);
  assert.equal(responses.length, 1, 'an active mutation owns its membership');
  context.activeTagEditMutationClaim = null;
  assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), null);
  const settledLoad = context.loadTrackModalAlbumDetails(preview.key);
  const canonical = { ...optimistic, name: 'Canonical Album' };
  responses[1]({ ok: true, status: 200, json: async () => ({ ok: true, album: canonical }) });
  assert.equal(await settledLoad, canonical);
});

for (const speculative of [false, true]) {
  test(`same-revision ${speculative ? 'speculative' : 'foreground'} hydration retains optimistic ownership until settlement`, async () => {
    const preview = { key: 'same-revision-owned', name: 'Owned Album', preview_only: true, tracks: [] };
    const stale = { ...preview, preview_only: false, tracks: [{ path: 'removed' }, { path: 'retained' }] };
    const optimistic = { ...stale, tracks: [{ path: 'retained' }] };
    const claim = { generation: 1 };
    const responses = [];
    const { context } = loadHelper({ initialAlbums: [preview], inventoryMutationRevision: 7,
      activeTagEditMutationClaim: claim,
      onFetchAlbumDetails: () => new Promise(resolve => responses.push(resolve)),
    });
    const pending = context.loadTrackModalAlbumDetails(preview.key, { speculative });
    context.cacheHydratedTrackModalAlbum(preview.key, optimistic, { tagEditMutationClaim: claim });
    responses[0]({ ok: true, status: 200, json: async () => ({ ok: true, album: stale }) });
    assert.equal(await pending, optimistic, 'the waiting view must not render the pre-edit response');
    assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), optimistic);
    assert.equal(context.state.gallery.albumIndex.get(preview.key), optimistic);
    assert.equal(responses.length, 1);
    context.state.status.inventory_mutation_revision = 8;
    context.invalidateAllHydratedTrackModalAlbumDetails();
    assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), optimistic, 'the original claim remains attached');
    context.activeTagEditMutationClaim = null;
    assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), null);
    const settled = context.loadTrackModalAlbumDetails(preview.key);
    const canonical = { ...optimistic, name: 'Canonical Album' };
    responses[1]({ ok: true, status: 200, json: async () => ({ ok: true, album: canonical }) });
    assert.equal(await settled, canonical);
    assert.equal(context.state.gallery.albumIndex.get(preview.key), canonical);
  });
}

test('same-revision hydration may replace a settled optimistic owner', async () => {
  const preview = { key: 'settled-owner', name: 'Album', preview_only: true, tracks: [] };
  const optimistic = { ...preview, preview_only: false, tracks: [{ path: 'retained' }] };
  const canonical = { ...optimistic, name: 'Authoritative album' };
  const claim = { generation: 1 };
  let respond;
  const { context } = loadHelper({ initialAlbums: [preview], inventoryMutationRevision: 7,
    activeTagEditMutationClaim: claim,
    onFetchAlbumDetails: () => new Promise(resolve => { respond = resolve; }),
  });
  const pending = context.loadTrackModalAlbumDetails(preview.key);
  context.cacheHydratedTrackModalAlbum(preview.key, optimistic, { tagEditMutationClaim: claim });
  context.activeTagEditMutationClaim = null;
  respond({ ok: true, status: 200, json: async () => ({ ok: true, album: canonical }) });
  assert.equal(await pending, canonical);
  assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), canonical);
});

test('revision reload preserves a speculative detail request promoted to foreground', async () => {
  const preview = { key: 'promoted-album', name: 'Promoted Album', preview_only: true, tracks: [] };
  const album = { ...preview, preview_only: false, tracks: [{ path: 'track' }] };
  const responses = [];
  const { context } = loadHelper({ initialAlbums: [preview], inventoryMutationRevision: 7,
    onFetchAlbumDetails: ({ requestOptions }) => new Promise(resolve => responses.push({ requestOptions, resolve })),
  });
  context.queueTrackModalAlbumDetailsPrewarm(preview.key);
  assert.equal(responses[0].requestOptions.priority, 'low');
  const foreground = context.loadTrackModalAlbumDetails(preview.key);
  context.state.status.inventory_mutation_revision = 8;
  responses[0].resolve({ ok: true, status: 200, json: async () => ({ ok: true, album }) });
  await flushMicrotasks();
  assert.equal(responses.length, 2);
  assert.equal(responses[1].requestOptions.priority, 'high');
  context.cancelTrackModalAlbumDetailsPrewarms();
  assert.equal(responses[1].requestOptions.signal.aborted, false);
  responses[1].resolve({ ok: true, status: 200, json: async () => ({ ok: true, album }) });
  assert.equal(await foreground, album);
});

test('an open right after prewarms are cancelled never joins the aborted request', async () => {
  const preview = { key: 'late-abort-album', name: 'Late Abort Album', preview_only: true, tracks: [] };
  const album = { ...preview, preview_only: false, tracks: [{ path: 'track' }] };
  const { context } = loadHelper({ initialAlbums: [preview],
    // An abort that lands while the body is read rejects in a later task, not at once.
    onFetchAlbumDetails: ({ requestOptions }) => (requestOptions.signal
      ? new Promise((_resolve, reject) => requestOptions.signal.addEventListener('abort', () => {
        setTimeout(() => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), 0);
      }, { once: true }))
      : Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true, album }) })),
  });
  context.queueTrackModalAlbumDetailsPrewarm(preview.key);
  context.cancelTrackModalAlbumDetailsPrewarms();
  const foreground = context.loadTrackModalAlbumDetails(preview.key);
  assert.equal(await foreground, album);
  assert.equal(context.fetchCalls.length, 2, 'the open starts its own request');
});

test('opening a preview album renders all known edition tabs before details resolve', () => {
  const album = { key: 'alpha', name: 'Album', preview_only: true, tracks: [] };
  const { context } = loadHelper({ onFetchAlbumDetails: () => new Promise(() => {}) });
  let rendered = [];
  context.renderTrackModalTabs = () => {
    rendered = Array.from(context.state.modalReleases, release => release.key);
  };
  context.openTrackModal(album);
  assert.deepEqual(rendered, ['alpha', 'beta']);
  assert.deepEqual(context.renderTrackModalReleaseCalls, []);
});

test('opening another preview album replaces its mobile identity before presentation', () => {
  const { context, mobileAlbumIdentity } = loadHelper({
    onFetchAlbumDetails: () => new Promise(() => {}),
  });
  const elements = context.getTrackModalElements();
  elements.title.textContent = 'Previous Artist - Previous Album - 1999';
  elements.list.innerHTML = '<li>Previous Track</li>';
  mobileAlbumIdentity.textContent = 'Previous Artist - Previous Album - 1999';

  context.openTrackModal({
    key: 'next-album',
    album_artist: 'Next Artist',
    name: 'Next Album',
    year: 2026,
    preview_only: true,
  });

  const presentations = context.mobileAlbumPagePresentations.filter(
    (presentation) => presentation.key === 'next-album',
  );
  assert.equal(presentations.length, 1);
  assert.equal(presentations[0].title, 'Next Artist - Next Album - 2026');
  assert.equal(presentations[0].mobileIdentity, 'Next Artist - Next Album - 2026');
  assert.match(presentations[0].list, /Loading album details/);
  assert.match(presentations[0].list, /library-loader-spinner/);
  assert.doesNotMatch(presentations[0].list, /Previous Track/);
});

test('opening a mobile album recomposes it after mobile page presentation', () => {
  const { context } = loadHelper({
    onFetchAlbumDetails: () => new Promise(() => {}),
  });
  let presented = false;
  let recomposedAfterPresentation = false;
  context.presentMobileAlbumPage = () => {
    presented = true;
  };
  context.syncMobileAlbumComposition = () => {
    recomposedAfterPresentation ||= presented;
  };

  context.openTrackModal({
    key: 'mobile-album',
    name: 'Mobile Album',
    preview_only: true,
  });

  assert.equal(recomposedAfterPresentation, true);
});

async function run() {
  {
    const { context, trackModal } = loadHelper();
    context.openTrackModal({ key: 'alpha', album_id: 1, name: 'Album Alpha' });
    await flushMicrotasks();

    assert.equal(trackModal.hidden, false);
    assert.equal(context.state.modalReleaseIndex, 0);
    assert.equal(context.state.modalReleases.length, 2);
    // The gallery album renders at once and asks for its details by its own id; details without
    // MusicBrainz or Discogs data draw nothing again (INT-036; the MusicBrainz case is tested below).
    assert.deepEqual(context.fetchCalls.map((call) => call.url), ['/album-details?album_key=alpha&album_id=1']);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.equal(context.attachSharedPlayerCalls, 1);
    assert.equal(context.clearPendingSelectedArtistReconcileCalls, 1);
    assert.deepEqual(context.loadProblematicFilesCalls, []);
    assert.equal(context.document.body.classList.contains('modal-open'), true);
  }

  {
    const previewAlbum = { key: 'alpha', name: 'Album Alpha Preview', preview_only: true };
    const hydratedAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: false,
      tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac' }],
    };
    const { context } = loadHelper({
      initialAlbums: [previewAlbum],
      fetchedAlbum: hydratedAlbum,
    });

    context.document.getElementById('utility-modal').hidden = false;
    context.openTrackModal(previewAlbum, { coverLightboxGallery: false, foreground: true });
    assert.equal(context.document.getElementById('track-modal').classList.contains('is-above-settings'), true);
    assert.equal(
      context.state.ui.trackModalCoverLightboxGallery,
      false,
      'the player-origin modal must enter single-cover mode before detail hydration',
    );
    await flushMicrotasks();

    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.equal(
      context.state.ui.trackModalCoverLightboxGallery,
      false,
      'detail hydration must preserve the player-origin single-cover mode',
    );
    assert.equal(context.document.getElementById('track-modal').classList.contains('is-above-settings'), true,
      'normal detail hydration retains the player-requested foreground order');

    context.openTrackModal({ key: 'beta', name: 'Album Beta', tracks: [] });
    assert.equal(
      context.state.ui.trackModalCoverLightboxGallery,
      true,
      'an ordinary album open must restore gallery lightbox navigation',
    );
  }

  {
    const compactAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: false,
      tracks: [],
      track_count_preview: 16,
    };
    const hydratedAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: false,
      tracks: Array.from({ length: 16 }, (_value, index) => ({
        path: `C:\\Music\\Album Alpha\\${String(index + 1).padStart(2, '0')} Track.flac`,
      })),
    };
    const { context, trackModal } = loadHelper({
      initialAlbums: [compactAlbum],
      fetchedAlbum: hydratedAlbum,
    });

    context.openTrackModal(compactAlbum);

    assert.equal(trackModal.hidden, false, 'the loading shell must open immediately');
    assert.match(
      context.getTrackModalElements().list.innerHTML,
      /Loading album details/,
      'the compact album must show the loading shell while full membership is fetched',
    );
    assert.equal(context.fetchCalls.length, 1, 'the compact album must request details exactly once');
    assert.equal(context.fetchCalls[0].url, '/album-details?album_key=alpha');

    await flushMicrotasks();

    assert.equal(context.fetchCalls.length, 1, 'hydration must not duplicate the detail request');
    assert.equal(context.renderTrackModalReleaseAlbums.length, 1);
    assert.equal(context.renderTrackModalReleaseAlbums[0].tracks.length, 16);
  }

  {
    const partiallyRestoredAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: false,
      tracks: [{ path: 'C:\\Music\\Album Alpha\\02 Restored Track.flac' }],
      track_count_preview: 15,
    };
    const hydratedAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: false,
      tracks: Array.from({ length: 15 }, (_value, index) => ({
        path: `C:\\Music\\Album Alpha\\${String(index + 1).padStart(2, '0')} Track.flac`,
      })),
      track_count_preview: 15,
    };
    const { context, trackModal } = loadHelper({
      initialAlbums: [partiallyRestoredAlbum],
      fetchedAlbum: hydratedAlbum,
    });

    context.openTrackModal(partiallyRestoredAlbum);

    assert.match(
      context.getTrackModalElements().list.innerHTML,
      /Loading album details/,
      'an optimistic partial restore must not render as complete membership',
    );
    assert.equal(context.fetchCalls.length, 1, 'a declared-count mismatch must request full details');

    await flushMicrotasks();

    assert.equal(trackModal.hidden, false);
    assert.equal(context.renderTrackModalReleaseAlbums.length, 1);
    assert.equal(context.renderTrackModalReleaseAlbums[0].tracks.length, 15);
  }

  {
    const compactMergedAlbum = {
      key: 'merged-album',
      name: 'Merged Album',
      album_artist: 'Merge Artist',
      preview_only: true,
      tracks: [],
      track_count_preview: 11,
    };
    const optimisticMergedAlbum = {
      ...compactMergedAlbum,
      preview_only: false,
      tracks: [{ path: 'C:\\Music\\Merge Artist\\Merged Album\\11 Moved Track.flac' }],
      track_count_preview: 1,
    };
    const canonicalMergedAlbum = {
      ...compactMergedAlbum,
      preview_only: false,
      tracks: Array.from({ length: 11 }, (_value, index) => ({
        path: `C:\\Music\\Merge Artist\\Merged Album\\${String(index + 1).padStart(2, '0')} Track.flac`,
      })),
      track_count_preview: 11,
    };
    const { context } = loadHelper({
      initialAlbums: [compactMergedAlbum],
      fetchedAlbum: canonicalMergedAlbum,
    });

    context.cacheHydratedTrackModalAlbum(compactMergedAlbum.key, optimisticMergedAlbum, {
      tagEditMutationClaim: { id: 'merge-in-flight' },
    });

    assert.strictEqual(
      context.state.gallery.albumIndex.get(compactMergedAlbum.key),
      compactMergedAlbum,
      'a partial optimistic merge must not replace the compact card that declares full membership',
    );
    const resolvedMergedAlbum = await context.loadTrackModalAlbumDetails(compactMergedAlbum.key);
    assert.strictEqual(resolvedMergedAlbum, canonicalMergedAlbum);
    assert.equal(resolvedMergedAlbum.tracks.length, 11);
    assert.equal(context.fetchCalls.length, 1, 'opening the merged card must fetch canonical membership');
  }

  {
    const indexedAlpha = { key: 'alpha', name: 'Album Alpha Preview', preview_only: true };
    const indexedBeta = { key: 'beta', name: 'Album Beta Preview', preview_only: true };
    const hydratedAlpha = {
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: false,
      tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac' }],
    };
    const { context } = loadHelper({ initialAlbums: [indexedAlpha, indexedBeta] });
    const alphaButton = new context.HTMLElement('alpha-action');
    alphaButton.setAttribute('data-album-key', 'alpha');
    const betaButton = new context.HTMLElement('beta-action');
    betaButton.setAttribute('data-album-key', 'beta');

    context.openTrackModal(hydratedAlpha);

    assert.strictEqual(context.resolveTrackModalActionAlbum(alphaButton), hydratedAlpha);
    assert.strictEqual(context.resolveTrackModalActionAlbum(betaButton), indexedBeta);

    context.state.modalReleases = [];
    context.state.modalReleaseIndex = 0;

    assert.strictEqual(context.resolveTrackModalActionAlbum(alphaButton), indexedAlpha);
  }

  {
    const compactAlbum = {
      key: 'susanne-key',
      name: 'Revelations of Divine Love',
      album_artist: 'Susanne Sundfør with Kit Downes',
      preview_only: true,
      track_count_preview: 13,
    };
    const hydratedAlbum = {
      ...compactAlbum,
      preview_only: false,
      tracks: Array.from({ length: 13 }, (_, index) => ({
        path: `C:\\Music\\Revelations of Divine Love\\${index + 1}.mp3`,
      })),
    };
    const { context } = loadHelper({
      initialAlbums: [compactAlbum],
      fetchedAlbum: hydratedAlbum,
    });
    const actionButton = new context.HTMLElement('susanne-cover-action');
    actionButton.setAttribute('data-album-key', compactAlbum.key);

    const resolved = await context.resolveHydratedTrackModalActionAlbum(actionButton);

    assert.strictEqual(resolved, hydratedAlbum);
    assert.equal(context.fetchCalls.length, 1);
    assert.equal(context.fetchCalls[0].url, '/album-details?album_key=susanne-key');
    assert.equal(resolved.tracks.length, 13);
  }

  {
    const hydratedAlbum = {
      key: 'hydrated-cover-album',
      album_id: 3,
      name: 'Hydrated Cover Album',
      preview_only: false,
      tracks: [{ path: 'C:\\Music\\Hydrated Cover Album\\01 Track.flac' }],
    };
    const { context } = loadHelper({ initialAlbums: [hydratedAlbum] });
    const actionButton = new context.HTMLElement('hydrated-cover-action');
    actionButton.setAttribute('data-album-key', hydratedAlbum.key);
    context.openTrackModal(hydratedAlbum);

    const resolved = await context.resolveHydratedTrackModalActionAlbum(actionButton);

    assert.strictEqual(resolved, hydratedAlbum);
    // The only request is the open album's details (MusicBrainz fields), not the action's.
    assert.equal(context.fetchCalls.length, 1);
  }

  {
    const compactAlbum = {
      key: 'failed-cover-album',
      name: 'Failed Cover Album',
      preview_only: true,
      track_count_preview: 1,
    };
    const { context } = loadHelper({
      initialAlbums: [compactAlbum],
      onFetchAlbumDetails() {
        throw new Error('album details unavailable');
      },
    });
    const actionButton = new context.HTMLElement('failed-cover-action');
    actionButton.setAttribute('data-album-key', compactAlbum.key);

    const resolved = await context.resolveHydratedTrackModalActionAlbum(actionButton);

    assert.equal(resolved, null);
    assert.deepEqual(context.showToastCalls, [{
      message: 'Unable to load album details.',
      tone: 'error',
      duration: 3200,
    }]);
  }

  {
    const { context, trackModal } = loadHelper({
      busy: true,
      onFetchAlbumDetails({ indexedAlbums, url }) {
        assert.equal(url, '/album-details?album_key=alpha');
        const album = {
          key: 'alpha',
          name: 'Album Alpha',
          tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac' }],
        };
        indexedAlbums.set('alpha', album);
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({ ok: true, album }),
        };
      },
    });
    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true });
    await flushMicrotasks();

    assert.equal(trackModal.hidden, false);
    assert.equal(context.fetchCalls.length, 1);
    assert.equal(context.fetchCalls[0].requestOptions.headers.Accept, 'application/json');
    assert.equal(context.showToastCalls.length, 0);
    assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, '');
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
  }

  {
    const scheduling = [];
    const hydratedAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac' }],
    };
    const { context } = loadHelper({
      virtualGrid: {
        suspendSelectedArtistCoverLoadsForUserAction() {
          scheduling.push('covers-suspended');
          return 7;
        },
        resumeSelectedArtistCoverLoadsAfterUserAction(token) {
          scheduling.push(`covers-resumed:${token}`);
        },
      },
      onFetchAlbumDetails({ indexedAlbums }) {
        assert.deepEqual(scheduling, ['covers-suspended']);
        indexedAlbums.set('alpha', hydratedAlbum);
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({ ok: true, album: hydratedAlbum }),
        };
      },
    });

    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true });
    await flushMicrotasks();

    assert.deepEqual(scheduling, ['covers-suspended', 'covers-resumed:7']);
  }

  for (const completionOrder of [['beta', 'alpha'], ['alpha', 'beta']]) {
    const suspensionHarness = createCoverSuspensionHarness();
    const pendingResponses = new Map();
    const { context } = loadHelper({
      virtualGrid: suspensionHarness.virtualGrid,
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true },
        { key: 'beta', name: 'Album Beta', preview_only: true },
      ],
      onFetchAlbumDetails({ url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return new Promise((resolve) => pendingResponses.set(albumKey, resolve));
      },
    });

    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true });
    context.openTrackModal({ key: 'beta', name: 'Album Beta', preview_only: true });

    assert.equal(suspensionHarness.calls.suspend, 1);
    assert.deepEqual(suspensionHarness.calls.acquired, [1, 2]);
    assert.deepEqual([...suspensionHarness.activeTokens], [1, 2]);

    for (const [index, albumKey] of completionOrder.entries()) {
      pendingResponses.get(albumKey)({
        ok: true,
        status: 200,
        json: () => Promise.resolve({
          ok: true,
          album: { key: albumKey, name: `Album ${albumKey}`, tracks: [] },
        }),
      });
      pendingResponses.delete(albumKey);
      await flushMicrotasks();
      if (index === 0) {
        assert.equal(suspensionHarness.calls.resume, 0);
      }
    }

    assert.equal(suspensionHarness.calls.resume, 1);
    assert.deepEqual(
      suspensionHarness.calls.released,
      completionOrder.map((albumKey) => (albumKey === 'alpha' ? 1 : 2)),
    );
    assert.equal(suspensionHarness.activeTokens.size, 0);
  }

  {
    const navigationToken = 40;
    const suspensionHarness = createCoverSuspensionHarness([navigationToken]);
    const pendingResponses = new Map();
    const { context } = loadHelper({
      virtualGrid: suspensionHarness.virtualGrid,
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true },
        { key: 'beta', name: 'Album Beta', preview_only: true },
      ],
      onFetchAlbumDetails({ url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return new Promise((resolve) => pendingResponses.set(albumKey, resolve));
      },
    });

    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true });
    context.openTrackModal({ key: 'beta', name: 'Album Beta', preview_only: true });
    assert.deepEqual([...suspensionHarness.activeTokens], [navigationToken, 41, 42]);

    context.closeTrackModal();

    assert.deepEqual([...suspensionHarness.activeTokens], [navigationToken]);
    assert.deepEqual(suspensionHarness.calls.released, [41, 42]);
    assert.equal(suspensionHarness.calls.resume, 0);

    suspensionHarness.virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(navigationToken);
    assert.equal(suspensionHarness.calls.resume, 1);
  }

  {
    const { context, trackModal, trackModalCover, galleryImages } = loadHelper({
      galleryImageSources: ['/cover/one', '/cover/two'],
      onFetchAlbumDetails({ url }) {
        assert.equal(url, '/album-details?album_key=alpha');
        assert.equal(trackModal.hidden, false, 'the loading shell should be visible before the detail fetch starts');
        assert.deepEqual(
          galleryImages.map((image) => image.src),
          ['/cover/one', '/cover/two'],
          'opening the real modal must not strip already-loaded gallery image sources',
        );
        return new Promise(() => {});
      },
    });

    context.openTrackModal({
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: true,
      cover_ref: 'C:/Music/Album Alpha/cover.jpg',
    });

    assert.equal(trackModal.hidden, false);
    assert.equal(context.fetchCalls.length, 1);
    assert.deepEqual(context.modalSchedulingEvents, ['fetch-album-details']);
    // The shell shows the card's already-loaded preview (owner 2026-11-19), not a placeholder.
    assert.match(trackModalCover.innerHTML, /<img data-production-cover-src="\/cover\.png"/);
    assert.deepEqual(galleryImages.map((image) => image.src), ['/cover/one', '/cover/two']);
    assert.deepEqual(galleryImages.map((image) => image.dataset.modalSuspendedSrc), [undefined, undefined]);

    context.closeTrackModal();

    assert.deepEqual(galleryImages.map((image) => image.src), ['/cover/one', '/cover/two']);
    assert.deepEqual(galleryImages.map((image) => image.dataset.modalSuspendedSrc), [undefined, undefined]);
  }

  {
    const trackPath = 'C:\\Music\\Album Alpha\\01 Track.flac';
    const { context } = loadHelper({
      initialAlbums: [{
        key: 'alpha',
        name: 'Album Alpha',
        album_artist: 'Artist Alpha',
        preview_only: true,
        tracks: [{ path: trackPath }],
      }],
      onFetchAlbumDetails({ url }) {
        assert.equal(
          url,
          '/album-details?album_key=alpha',
          'album detail requests must use the stable album key instead of a track-path signature',
        );
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            ok: true,
            album: {
              key: 'alpha',
              name: 'Album Alpha',
              album_artist: 'Artist Alpha',
              tracks: [{ path: trackPath }],
            },
          }),
        };
      },
    });
    context.openTrackModal({
      key: 'alpha',
      name: 'Album Alpha',
      album_artist: 'Artist Alpha',
      preview_only: true,
      tracks: [{ path: trackPath }],
    });
    await flushMicrotasks();

    assert.equal(context.fetchCalls.length, 1);
    assert.equal(context.fetchCalls[0].url, '/album-details?album_key=alpha');
  }

  {
    const playbackContext = {
      kind: 'artist_page',
      end_behavior: 'stop',
      ordered_album_refs: ['alpha', 'beta'],
      albums: [
        { album_ref: 'alpha', can_play: true },
        { album_ref: 'beta', can_play: true },
      ],
    };
    const { context } = loadHelper({
      busy: true,
      onFetchAlbumDetails({ indexedAlbums }) {
        const album = {
          key: 'alpha',
          name: 'Album Alpha',
          tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac' }],
        };
        indexedAlbums.set('alpha', album);
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({ ok: true, album }),
        };
      },
    });
    context.state.view.playback_context = playbackContext;
    context.openTrackModal({
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: true,
      playback_context: playbackContext,
    });
    await flushMicrotasks();

    assert.strictEqual(context.getIndexedAlbum('alpha').playback_context, playbackContext);
    assert.strictEqual(context.state.modalReleases[0].playback_context, playbackContext);
  }

  {
    let resolveAlbumDetails;
    const { context, trackModal } = loadHelper({
      initialAlbums: [{ key: 'alpha', name: 'Album Alpha', preview_only: true }],
      onFetchAlbumDetails() {
        return new Promise((resolve) => {
          resolveAlbumDetails = resolve;
        });
      },
    });
    const staleMissingWarning = context.getTrackModalElements().missingWarning;
    staleMissingWarning.hidden = false;
    staleMissingWarning.innerHTML = '<div role="alert">Album details unavailable</div>';

    context.openTrackModal({
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: true,
      cover_ref: 'C:/Music/Album Alpha/cover.jpg',
    });
    const elements = context.getTrackModalElements();

    assert.equal(trackModal.hidden, false);
    assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, 'alpha');
    assert.equal(elements.folder.dataset.album, '');
    assert.equal(elements.folder.dataset.albumKey, 'alpha');
    assert.equal(elements.editTags.dataset.album, '');
    assert.equal(elements.editTags.dataset.albumKey, 'alpha');
    assert.match(elements.subtitle.textContent, /Loading album details/);
    assert.match(elements.list.innerHTML, /Loading album details/);
    assert.match(elements.cover.innerHTML, /<img data-production-cover-src="\/cover\.png"/);
    assert.equal(elements.missingWarning.hidden, true);
    assert.equal(elements.missingWarning.innerHTML, '');
    assert.equal(context.buildAlbumDisplayCoverUrlCalls.length, 1, 'the shell resolves only the card preview URL');
    assert.deepEqual(context.renderTrackModalReleaseCalls, []);

    const hydratedAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      cover_ref: 'C:/Music/Album Alpha/cover.jpg',
      tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac' }],
    };
    resolveAlbumDetails({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ ok: true, album: hydratedAlbum }),
    });
    await flushMicrotasks();

    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.equal(context.renderTrackModalReleaseAlbums[0].cover_ref, hydratedAlbum.cover_ref);
    assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, '');

    context.closeTrackModal();
    await flushMicrotasks();

    assert.equal(trackModal.hidden, true);
    assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, '');
    assert.equal(elements.title.textContent, '');
    assert.equal(elements.cover.innerHTML, '');
    assert.equal(elements.missingWarning.hidden, true);
    assert.equal(elements.missingWarning.innerHTML, '');
    assert.equal(elements.list.innerHTML, '');
    assert.equal(elements.folder.dataset.album, '');
    assert.equal(elements.folder.dataset.albumKey, '');
    assert.equal(elements.editTags.dataset.album, '');
    assert.equal(elements.editTags.dataset.albumKey, '');
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
  }

  {
    const { context, trackModal } = loadHelper({
      onFetchAlbumDetails() {
        return new Promise(() => {});
      },
    });
    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true });
    context.closeTrackModal();
    context.openTrackModal({ key: 'alpha', name: 'Album Alpha' });
    await flushMicrotasks();

    assert.equal(trackModal.hidden, false);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, '');
  }

  {
    const { context } = loadHelper({
      onFetchAlbumDetails() {
        return {
          ok: false,
          status: 500,
          json: () => Promise.resolve({ ok: false, error: 'Album details failed' }),
        };
      },
    });
    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true });
    await flushMicrotasks();

    assert.equal(context.showToastCalls.length, 1);
    assert.equal(context.showToastCalls[0].message, 'Unable to load album details.');
    assert.equal(context.consoleErrorCalls.length, 1);
  }

  {
    const pendingFetches = new Map();
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
        { key: 'beta', name: 'Album Beta', preview_only: true, tracks: [] },
      ],
      onFetchAlbumDetails({ indexedAlbums, url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return new Promise((resolve) => {
          pendingFetches.set(albumKey, () => {
            const album = {
              key: albumKey,
              name: albumKey === 'alpha' ? 'Album Alpha' : 'Album Beta',
              tracks: [{ path: `C:\\Music\\${albumKey}\\01 Track.flac` }],
            };
            resolve({
              ok: true,
              status: 200,
              json: () => Promise.resolve({ ok: true, album }),
            });
          });
        });
      },
    });
    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true });
    context.openTrackModal({ key: 'beta', name: 'Album Beta', preview_only: true });
    assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, 'beta');

    pendingFetches.get('alpha')();
    await flushMicrotasks();
    assert.deepEqual(context.renderTrackModalReleaseCalls, []);
    assert.equal((context.getIndexedAlbum('alpha')?.tracks || []).length, 1);

    pendingFetches.get('beta')();
    await flushMicrotasks();

    assert.equal(context.fetchCalls.length, 2);
    assert.deepEqual(
      context.fetchCalls.map((call) => call.url),
      ['/album-details?album_key=alpha', '/album-details?album_key=beta'],
    );
    assert.equal((context.getIndexedAlbum('beta')?.tracks || []).length, 1);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['beta']);
    assert.equal(context.showToastCalls.length, 0);
  }

  {
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
      ],
      onFetchAlbumDetails({ url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            ok: true,
            album: {
              key: albumKey,
              name: 'Album Alpha',
              preview_only: false,
              tracks: [{ path: `C:\\Music\\${albumKey}\\01 Track.flac` }],
            },
          }),
        };
      },
    });
    const scrollEl = new context.HTMLElement('scroll');
    scrollEl.getBoundingClientRect = () => ({ top: 0, bottom: 500, width: 400, height: 500 });
    const button = new context.HTMLElement('alpha-button');
    button.setAttribute('data-album-key', 'alpha');
    button.getBoundingClientRect = () => ({ top: 20, bottom: 60, width: 200, height: 40 });
    const containerEl = new context.HTMLElement('artist-groups');
    containerEl.querySelectorAll = (selector) => (
      selector === '.album-title-button[data-open-tracklist="1"][data-album-key]' ? [button] : []
    );

    context.queueVisibleTrackModalAlbumDetailsPrewarm(containerEl, scrollEl, 2);
    await flushMicrotasks();

    assert.equal(context.fetchCalls.length, 1);
    assert.equal((context.getIndexedAlbum('alpha')?.tracks || []).length, 1);

    context.openTrackModal(context.getIndexedAlbum('alpha'));

    assert.equal(context.fetchCalls.length, 1);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
  }

  {
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
      ],
      onFetchAlbumDetails({ url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            ok: true,
            album: {
              key: albumKey,
              name: 'Album Alpha',
              preview_only: false,
              tracks: [{ path: `C:\\Music\\${albumKey}\\01 Track.flac` }],
            },
          }),
        };
      },
    });

    context.queueTrackModalAlbumDetailsPrewarm('alpha');
    await flushMicrotasks();
    assert.equal(context.fetchCalls.length, 1);

    context.state.gallery.albumIndex.set('alpha', {
      key: 'alpha',
      name: 'Album Alpha',
      preview_only: true,
      tracks: [],
    });
    context.openTrackModal(context.getIndexedAlbum('alpha'));
    await flushMicrotasks();

    assert.equal(context.fetchCalls.length, 1);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
  }

  {
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
      ],
      onFetchAlbumDetails({ url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            ok: true,
            album: {
              key: albumKey,
              name: 'Album Alpha',
              preview_only: false,
              tracks: [{ path: `C:\\Music\\${albumKey}\\01 Track.flac` }],
            },
          }),
        };
      },
    });
    context.cacheHydratedTrackModalAlbum = () => {
      context.state.gallery.albumIndex.set('alpha', {
        key: 'alpha',
        name: 'Album Alpha',
        preview_only: true,
        tracks: [],
      });
    };

    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] });
    await flushMicrotasks();

    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.equal(context.state.ui.pendingTrackModalLoadAlbumKey, '');
  }

  {
    const pendingFetches = new Map();
    const albums = ['alpha', 'beta', 'gamma', 'delta'].map((key) => ({
      key,
      name: `Album ${key}`,
      preview_only: true,
      tracks: [],
    }));
    const { context } = loadHelper({
      initialAlbums: albums,
      onFetchAlbumDetails({ url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return new Promise((resolve) => {
          if (!pendingFetches.has(albumKey)) pendingFetches.set(albumKey, []);
          pendingFetches.get(albumKey).push(resolve);
        });
      },
    });
    const resolveFetch = (albumKey) => {
      pendingFetches.get(albumKey).forEach((resolve) => resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({
          ok: true,
          album: {
            key: albumKey,
            name: `Album ${albumKey}`,
            preview_only: false,
            tracks: [{ path: `C:\\Music\\${albumKey}\\01 Track.flac` }],
          },
        }),
      }));
      pendingFetches.delete(albumKey);
    };

    context.queueTrackModalAlbumDetailsPrewarm('alpha');
    context.queueTrackModalAlbumDetailsPrewarm('beta');
    context.queueTrackModalAlbumDetailsPrewarm('gamma');

    assert.deepEqual(
      context.fetchCalls.map((call) => call.url),
      ['/album-details?album_key=alpha', '/album-details?album_key=beta'],
      'speculative prewarming should cap concurrent requests at two',
    );

    context.openTrackModal(context.getIndexedAlbum('alpha'));
    assert.equal(context.fetchCalls.length, 2, 'a user open should promote and reuse the speculative request');

    context.openTrackModal(context.getIndexedAlbum('gamma'));
    assert.equal(context.fetchCalls.length, 3, 'a direct user open should bypass the speculative limit');

    resolveFetch('gamma');
    await flushMicrotasks();
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['gamma']);

    resolveFetch('alpha');
    resolveFetch('beta');
    await flushMicrotasks();
    context.queueTrackModalAlbumDetailsPrewarm('delta');
    assert.equal(context.fetchCalls.at(-1).url, '/album-details?album_key=delta');

    resolveFetch('delta');
    await flushMicrotasks();
  }

  {
    const pendingFetches = new Map();
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
        { key: 'beta', name: 'Album Beta', preview_only: true, tracks: [] },
      ],
      onFetchAlbumDetails({ url, requestOptions }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return new Promise((resolve, reject) => {
          pendingFetches.set(albumKey, { reject, resolve });
          requestOptions.signal?.addEventListener('abort', () => {
            const error = new Error('speculative prewarm aborted');
            error.name = 'AbortError';
            reject(error);
          }, { once: true });
        });
      },
    });

    context.queueTrackModalAlbumDetailsPrewarm('alpha');
    context.queueTrackModalAlbumDetailsPrewarm('beta');
    assert.equal(context.fetchCalls.every((call) => call.requestOptions.signal), true);

    context.cancelTrackModalAlbumDetailsPrewarms();
    await flushMicrotasks();

    assert.equal(context.fetchCalls.every((call) => call.requestOptions.signal.aborted), true);
    assert.equal(pendingFetches.size, 2);
  }

  {
    let resolvePromotedFetch;
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
      ],
      onFetchAlbumDetails({ requestOptions }) {
        if (requestOptions.signal) {
          return new Promise((resolve, reject) => {
            resolvePromotedFetch = resolve;
            requestOptions.signal.addEventListener('abort', () => {
              const error = new Error('speculative prewarm aborted');
              error.name = 'AbortError';
              reject(error);
            }, { once: true });
          });
        }
        throw new Error('the interactive open must reuse the promoted speculative request');
      },
    });

    context.queueTrackModalAlbumDetailsPrewarm('alpha');
    context.openTrackModal(context.getIndexedAlbum('alpha'));

    assert.equal(context.fetchCalls.length, 1, 'an interactive open must reuse an in-flight prewarm');
    assert.equal(context.fetchCalls[0].requestOptions.signal.aborted, false);

    context.cancelTrackModalAlbumDetailsPrewarms();
    assert.equal(context.fetchCalls[0].requestOptions.signal.aborted, false,
      'global speculative cancellation must not abort a prewarm promoted by a user open');
    resolvePromotedFetch({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        ok: true,
        album: {
          key: 'alpha',
          name: 'Album Alpha',
          preview_only: false,
          tracks: [{ path: 'C:\\Music\\alpha\\01 Track.flac' }],
        },
      }),
    });
    await flushMicrotasks();

    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.equal(context.showToastCalls.length, 0);
  }

  {
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
      ],
    });
    context.state.ui.searchDraftQuery = 'Joseph';
    context.state.view.query = '';

    context.queueTrackModalAlbumDetailsPrewarm('alpha');

    assert.deepEqual(
      context.fetchCalls,
      [],
      'a pending foreground search draft must block new speculative album-detail work',
    );
  }

  {
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
      ],
    });
    context.state.ui.searchDraftQuery = '';
    context.state.ui.albumDetailPrewarmSearchSuspended = true;
    context.state.view.query = '';

    context.queueTrackModalAlbumDetailsPrewarm('alpha');

    assert.deepEqual(
      context.fetchCalls,
      [],
      'an active search-intent suspension must survive draft normalization until navigation settles',
    );
  }

  {
    const cacheLimit = 48; // TRACK_MODAL_HYDRATED_ALBUM_DETAILS_LIMIT: two screens of prefetched cards.
    const previews = Array.from({ length: cacheLimit + 2 }, (_value, index) => ({
      key: `album-${index + 1}`,
      name: `Album ${index + 1}`,
      preview_only: true,
      tracks: [],
    }));
    const { context } = loadHelper({
      initialAlbums: previews,
      onFetchAlbumDetails({ url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            ok: true,
            album: {
              key: albumKey,
              name: `Hydrated ${albumKey}`,
              preview_only: false,
              tracks: [{ path: `C:\\Music\\${albumKey}\\01 Track.flac` }],
            },
          }),
        };
      },
    });

    assert.equal(vm.runInContext('TRACK_MODAL_HYDRATED_ALBUM_DETAILS_LIMIT', context), cacheLimit);
    for (let index = 1; index <= cacheLimit + 1; index += 1) {
      await context.loadTrackModalAlbumDetails(`album-${index}`);
    }

    assert.equal(context.getIndexedAlbum('album-1').preview_only, true, 'the oldest hydrated album should be evicted');
    assert.equal(context.getIndexedAlbum('album-2').preview_only, false);
    await context.loadTrackModalAlbumDetails('album-2');
    await context.loadTrackModalAlbumDetails(`album-${cacheLimit + 2}`);

    assert.equal(context.getIndexedAlbum('album-2').preview_only, false, 'a cache hit should refresh LRU order');
    assert.equal(context.getIndexedAlbum('album-3').preview_only, true, 'the next-oldest album should be evicted');
    assert.equal(context.fetchCalls.length, cacheLimit + 2, 'hydrated cache hits should not refetch');
  }

  {
    const preview = {
      key: 'gallery-alpha',
      request_key: 'request-alpha',
      identity_key: 'identity-alpha',
      name: 'Album Alpha',
      preview_only: true,
      tracks: [],
    };
    const { context } = loadHelper({
      initialAlbums: [preview],
      onFetchAlbumDetails() {
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            ok: true,
            album: {
              ...preview,
              preview_only: false,
              tracks: [{ path: 'C:\\Music\\alpha\\01 Track.flac' }],
            },
          }),
        };
      },
    });
    context.state.gallery.albumIndex.set('request-alpha', preview);
    context.state.gallery.albumIndex.set('identity-alpha', preview);

    const prewarm = context.loadTrackModalAlbumDetails('request-alpha');
    const sharedUserLoad = context.loadTrackModalAlbumDetails('identity-alpha');
    assert.equal(sharedUserLoad, prewarm, 'request and identity aliases should share an in-flight load');
    await prewarm;

    const cachedAliasLoad = await context.loadTrackModalAlbumDetails('identity-alpha');
    assert.equal(cachedAliasLoad.preview_only, false);
    assert.equal(context.fetchCalls.length, 1, 'all hydrated aliases should resolve from one cached album');
  }

  {
    const suffixAlias = 'ddt::studio-records4::fixture-edition';
    const staleHydratedSuffix = {
      key: suffixAlias,
      request_key: suffixAlias,
      identity_key: suffixAlias,
      name: 'Studio Records4',
      album_artist: 'DDT',
      year: 1999,
      edition: 'Fixture Edition',
      preview_only: false,
      tracks: Array.from({ length: 13 }, (_value, index) => ({
        path: `C:\\Music\\DDT\\Studio Records\\${String(index + 4).padStart(2, '0')}.mp3`,
      })),
    };
    const compactSuffix = {
      key: suffixAlias,
      request_key: suffixAlias,
      identity_key: suffixAlias,
      name: 'Studio Records4',
      album_artist: 'DDT',
      year: 1999,
      edition: 'Fixture Edition',
      preview_only: true,
      track_count_preview: 1,
      tracks: [],
    };
    const hydratedSuffix = {
      ...compactSuffix,
      preview_only: false,
      tracks: [{
        path: 'C:\\Music\\DDT\\Studio Records\\03.mp3',
      }],
    };
    const { context } = loadHelper({
      initialAlbums: [compactSuffix],
      fetchedAlbum: hydratedSuffix,
    });

    context.cacheHydratedTrackModalAlbum(suffixAlias, staleHydratedSuffix);
    context.state.gallery.albumIndex.set(suffixAlias, compactSuffix);
    context.state.modalReleases = [];
    context.state.modalReleaseIndex = 0;

    const resolvedSuffix = await context.loadTrackModalAlbumDetails(suffixAlias);

    assert.strictEqual(
      resolvedSuffix,
      hydratedSuffix,
      'a live compact suffix identity must reject stale hydrated membership cached under its alias',
    );
    assert.equal(
      context.fetchCalls.length,
      1,
      'the stale alias must be rehydrated from the suffix identity instead of opening the source cache',
    );
  }

  {
    const sourceAlias = 'ddt::studio-records';
    const staleHydratedSource = {
      key: sourceAlias,
      request_key: sourceAlias,
      identity_key: sourceAlias,
      name: 'Studio Records',
      album_artist: 'DDT',
      year: 1999,
      preview_only: false,
      tracks: Array.from({ length: 16 }, (_value, index) => ({
        path: `C:\\Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
        is_problematic: index < 4,
      })),
    };
    const compactSourceAfterSplit = {
      key: sourceAlias,
      request_key: sourceAlias,
      identity_key: sourceAlias,
      name: 'Studio Records',
      album_artist: 'DDT',
      year: 1999,
      preview_only: true,
      track_count_preview: 15,
      tracks: [],
    };
    const authoritativeSourceAfterSplit = {
      ...compactSourceAfterSplit,
      preview_only: false,
      tracks: staleHydratedSource.tracks.slice(1).map((track) => ({
        ...track,
        is_problematic: true,
      })),
    };
    const { context } = loadHelper({
      initialAlbums: [compactSourceAfterSplit],
      fetchedAlbum: authoritativeSourceAfterSplit,
    });

    context.cacheHydratedTrackModalAlbum(sourceAlias, staleHydratedSource, {
      aliases: [sourceAlias],
    });
    context.state.gallery.albumIndex.set(sourceAlias, compactSourceAfterSplit);

    context.invalidateHydratedTrackModalAlbumDetails([staleHydratedSource]);

    assert.strictEqual(
      context.state.gallery.albumIndex.get(sourceAlias),
      compactSourceAfterSplit,
      'invalidation must restore the live compact projection instead of leaving stale hydrated rows indexed',
    );
    const resolvedSource = await context.loadTrackModalAlbumDetails(sourceAlias);
    assert.strictEqual(resolvedSource, authoritativeSourceAfterSplit);
    assert.equal(context.fetchCalls.length, 1);
    assert.equal(
      resolvedSource.tracks.every((track) => track.is_problematic === true),
      true,
      'reopening a structurally edited source must use authoritative problem annotations',
    );
  }

  {
    const albumAlias = 'watcher::retagged-album';
    const compactAlbum = {
      key: albumAlias,
      request_key: albumAlias,
      identity_key: albumAlias,
      name: 'Retagged Album',
      album_artist: 'Watcher Artist',
      year: 2004,
      preview_only: true,
      track_count_preview: 1,
      tracks: [],
    };
    const staleHydratedAlbum = {
      ...compactAlbum,
      preview_only: false,
      tracks: [{ path: 'D:\\Music\\Watcher Artist\\Retagged Album\\01 Old title.mp3', title: 'Old title' }],
    };
    const freshHydratedAlbum = {
      ...compactAlbum,
      preview_only: false,
      tracks: [{ path: 'D:\\Music\\Watcher Artist\\Retagged Album\\01 Old title.mp3', title: 'New title' }],
    };
    const { context } = loadHelper({
      initialAlbums: [compactAlbum],
      fetchedAlbum: freshHydratedAlbum,
    });

    context.cacheHydratedTrackModalAlbum(albumAlias, staleHydratedAlbum, {
      aliases: [albumAlias],
    });
    context.state.gallery.albumIndex.set(albumAlias, staleHydratedAlbum);

    assert.equal(context.invalidateAllHydratedTrackModalAlbumDetails(), 1);
    assert.strictEqual(context.state.gallery.albumIndex.get(albumAlias), compactAlbum);
    const resolvedAlbum = await context.loadTrackModalAlbumDetails(albumAlias);
    assert.strictEqual(resolvedAlbum, freshHydratedAlbum);
    assert.equal(resolvedAlbum.tracks[0].title, 'New title');
  }

  {
    const albumAlias = 'watcher::revision-aware-album';
    const compactAlbum = {
      key: albumAlias,
      request_key: albumAlias,
      identity_key: albumAlias,
      name: 'Revision-aware Album',
      album_artist: 'Watcher Artist',
      year: 2005,
      preview_only: true,
      track_count_preview: 1,
      tracks: [],
    };
    const staleHydratedAlbum = {
      ...compactAlbum,
      preview_only: false,
      tracks: [{ path: 'D:\\Music\\Watcher Artist\\Revision-aware Album\\01 Old.mp3', title: 'Old' }],
    };
    const freshHydratedAlbum = {
      ...compactAlbum,
      preview_only: false,
      tracks: [{ path: 'D:\\Music\\Watcher Artist\\Revision-aware Album\\01 Fresh.mp3', title: 'Fresh' }],
    };
    const { context } = loadHelper({
      initialAlbums: [compactAlbum],
      fetchedAlbum: freshHydratedAlbum,
      inventoryMutationRevision: 7,
    });
    context.cacheHydratedTrackModalAlbum(albumAlias, staleHydratedAlbum, {
      aliases: [albumAlias],
    });

    context.state.status.inventory_mutation_revision = 8;
    const resolvedAlbum = await context.loadTrackModalAlbumDetails(albumAlias);

    assert.strictEqual(resolvedAlbum, freshHydratedAlbum);
    assert.equal(context.fetchCalls.length, 1);
  }

  {
    const albumAlias = 'rarity artist::selected track split fixture';
    const mutationClaim = { generation: 8, resourceKeys: [`album:${albumAlias}`] };
    const optimisticSourceAlbum = {
      key: albumAlias,
      request_key: albumAlias,
      identity_key: albumAlias,
      name: 'Selected Track Split Fixture',
      album_artist: 'Rarity Artist',
      preview_only: false,
      tracks: Array.from({ length: 17 }, (_value, index) => ({
        path: `D:\\Music\\Rarity Artist\\Selected Track Split Fixture\\${index + 2}.mp3`,
      })),
    };
    const staleServerAlbum = {
      ...optimisticSourceAlbum,
      tracks: [
        { path: 'D:\\Music\\Rarity Artist\\Selected Track Split Fixture\\1.mp3' },
        ...optimisticSourceAlbum.tracks,
      ],
    };
    const { context } = loadHelper({
      fetchedAlbum: staleServerAlbum,
      initialAlbums: [optimisticSourceAlbum],
      inventoryMutationRevision: 7,
      activeTagEditMutationClaim: mutationClaim,
    });
    context.cacheHydratedTrackModalAlbum(albumAlias, optimisticSourceAlbum, {
      aliases: [albumAlias],
      tagEditMutationClaim: mutationClaim,
    });

    context.state.status.inventory_mutation_revision = 8;
    const pendingResult = await context.loadTrackModalAlbumDetails(albumAlias);

    assert.strictEqual(
      pendingResult,
      optimisticSourceAlbum,
      'an unrelated revision observation must not replace a pending optimistic split with stale server membership',
    );
    assert.equal(context.fetchCalls.length, 0);

    context.activeTagEditMutationClaim = null;
    const settledResult = await context.loadTrackModalAlbumDetails(albumAlias);

    assert.strictEqual(settledResult, staleServerAlbum);
    assert.equal(
      context.fetchCalls.length,
      1,
      'normal revision invalidation must resume as soon as the optimistic mutation settles',
    );
  }

  {
    const removedPath = 'D:\\Synthetic Music\\Rarity Artist\\Two Tracks\\01 Apply Rarity.mp3';
    const siblingPath = 'D:\\Synthetic Music\\Rarity Artist\\Two Tracks\\02 Remain Editable.mp3';
    const staleAlbum = {
      key: 'rarity-album-before-save',
      request_key: 'request-before-save',
      identity_key: 'identity-before-save',
      name: 'Two Tracks',
      tracks: [
        { path: removedPath, title: 'Apply Rarity' },
        { path: siblingPath, title: 'Remain Editable' },
      ],
    };
    const currentStaleAlbum = {
      ...staleAlbum,
      key: 'rarity-album-current-modal',
      request_key: 'request-current-modal',
      identity_key: 'identity-current-modal',
    };
    const canonicalAlbum = {
      ...staleAlbum,
      key: 'rarity-album-after-save',
      request_key: 'request-after-save',
      identity_key: 'identity-after-save',
      tracks: [{ path: siblingPath, title: 'Remain Editable' }],
    };
    const { context } = loadHelper({ initialAlbums: [staleAlbum] });
    context.cacheHydratedTrackModalAlbum('request-before-save', staleAlbum);
    context.cacheHydratedTrackModalAlbum('request-current-modal', currentStaleAlbum);

    context.cacheHydratedTrackModalAlbum('request-after-save', canonicalAlbum, {
      aliases: [
        'request-before-save',
        'identity-before-save',
        'request-current-modal',
        'identity-current-modal',
      ],
    });

    for (const alias of [
      'request-before-save',
      'identity-before-save',
      'request-current-modal',
      'identity-current-modal',
      'request-after-save',
      'identity-after-save',
    ]) {
      assert.strictEqual(
        context.getCachedHydratedTrackModalAlbum(alias),
        canonicalAlbum,
        `${alias} should resolve the remaining-track album`,
      );
    }

    context.state.modalReleases = [canonicalAlbum];
    context.state.modalReleaseIndex = 0;
    const reopenEditButton = new context.HTMLElement('reopen-edit');
    reopenEditButton.setAttribute('data-album-key', 'request-before-save');
    const reopenedAlbum = context.resolveTrackModalActionAlbum(reopenEditButton);

    assert.strictEqual(reopenedAlbum, canonicalAlbum);
    assert.deepEqual(
      Array.from(reopenedAlbum.tracks, (track) => track.title),
      ['Remain Editable'],
    );
  }

  {
    const sharedRequestKey = 'rarity artist::sparse year edit fixture::fixture edition';
    const retainedSourceAlbum = {
      key: sharedRequestKey,
      name: 'Sparse Year Edit Fixture',
      album_artist: 'Rarity Artist',
      year: '2004',
      edition: 'Fixture Edition',
      tracks: Array.from({ length: 17 }, (_, index) => ({
        path: `D:\\Synthetic Music\\Rarity Artist\\Sparse Year Edit Fixture\\${index + 1}.mp3`,
      })),
    };
    const movedDestinationAlbum = {
      key: sharedRequestKey,
      name: 'Sparse Year Edit Fixture',
      album_artist: 'Rarity Artist',
      year: '2014',
      edition: 'Fixture Edition',
      tracks: [{
        path: 'D:\\Synthetic Music\\Rarity Artist\\Sparse Year Edit Fixture\\Moved.mp3',
      }],
    };
    const { context } = loadHelper({ initialAlbums: [movedDestinationAlbum] });
    context.cacheHydratedTrackModalAlbum(sharedRequestKey, movedDestinationAlbum);
    context.cacheHydratedTrackModalAlbum(sharedRequestKey, retainedSourceAlbum);
    context.state.modalReleases = [];
    context.state.modalReleaseIndex = 0;

    const sourceButton = new context.HTMLElement('source-year-card');
    sourceButton.setAttribute('data-album-key', sharedRequestKey);
    sourceButton.setAttribute(
      'data-album-version-key',
      context.getTrackModalAlbumVersionKey(retainedSourceAlbum),
    );
    const destinationButton = new context.HTMLElement('destination-year-card');
    destinationButton.setAttribute('data-album-key', sharedRequestKey);
    destinationButton.setAttribute(
      'data-album-version-key',
      context.getTrackModalAlbumVersionKey(movedDestinationAlbum),
    );

    assert.strictEqual(
      context.resolveTrackModalActionAlbum(sourceButton),
      retainedSourceAlbum,
      'the retained source card must resolve by its year-specific identity',
    );
    assert.strictEqual(
      context.resolveTrackModalActionAlbum(destinationButton),
      movedDestinationAlbum,
      'the moved destination card must resolve independently of shared-key insertion order',
    );
  }

  {
    const compactYearSplitAlbum = {
      key: 'rarity artist::sparse year edit fixture::fixture edition::year::2014',
      name: 'Sparse Year Edit Fixture',
      album_artist: 'Rarity Artist',
      year: '2014',
      edition: '',
      preview_only: true,
      track_count_preview: 1,
    };
    const { context } = loadHelper();
    context.state.gallery.albumIndex.clear();
    context.state.modalReleases = [];
    const newlyRenderedButton = new context.HTMLElement('new-year-card');
    newlyRenderedButton.setAttribute('data-album-key', compactYearSplitAlbum.key);
    newlyRenderedButton.setAttribute(
      'data-album-version-key',
      context.getTrackModalAlbumVersionKey(compactYearSplitAlbum),
    );
    newlyRenderedButton.setAttribute('data-album', JSON.stringify(compactYearSplitAlbum));

    const resolvedCompactAlbum = context.resolveTrackModalActionAlbum(newlyRenderedButton);
    assert.equal(resolvedCompactAlbum?.key, compactYearSplitAlbum.key);
    assert.equal(resolvedCompactAlbum?.year, compactYearSplitAlbum.year);
    assert.equal(resolvedCompactAlbum?.track_count_preview, 1);
  }

  {
    const staleRenderedAlbum = {
      key: 'rarity artist::sparse year edit fixture',
      name: 'Sparse Year Edit Fixture',
      album_artist: 'Rarity Artist',
      year: '2004',
      edition: '',
      preview_only: true,
      track_count_preview: 17,
    };
    const durableIndexedAlbum = {
      ...staleRenderedAlbum,
      key: 'rarity artist::sparse year edit fixture::year::2004',
    };
    const { context } = loadHelper({ initialAlbums: [durableIndexedAlbum] });
    context.state.modalReleases = [];
    const staleButton = new context.HTMLElement('stale-year-card');
    staleButton.setAttribute('data-album-key', staleRenderedAlbum.key);
    staleButton.setAttribute(
      'data-album-version-key',
      context.getTrackModalAlbumVersionKey(staleRenderedAlbum),
    );
    staleButton.setAttribute('data-album', JSON.stringify(staleRenderedAlbum));

    assert.strictEqual(
      context.resolveTrackModalActionAlbum(staleButton),
      durableIndexedAlbum,
      'a rendered card must rebind to its durable year key after watcher reconciliation',
    );
  }

  test('speculative Album Details prewarm includes the projected album id', async () => {
    const album = {
      album_id: 401,
      key: 'jordsjø / breidablik::watcher joint credit release',
      name: 'Watcher Joint Credit Release',
      preview_only: true,
      tracks: [],
    };
    const { context } = loadHelper({
      initialAlbums: [album],
      onFetchAlbumDetails() {
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            ok: true,
            album: { ...album, preview_only: false, tracks: [{ path: 'C:\\Music\\track.flac' }] },
          }),
        };
      },
    });

    context.queueTrackModalAlbumDetailsPrewarm(album.key);
    await flushMicrotasks();

    const requestUrl = new URL(`http://localhost${context.fetchCalls[0].url}`);
    assert.equal(requestUrl.searchParams.get('album_id'), '401');
  });

  test('openTrackModalForButton must not bypass the current-album identity resolver', () => {
    const originalTrackPath = 'D:\\Synthetic Music\\Rarity Artist\\Original\\01 Stay.mp3';
    const movedTrackPath = 'D:\\Synthetic Music\\Rarity Artist\\Destination\\02 Move.mp3';
    const liveOriginalAlbum = {
      key: 'live-original',
      request_key: 'request-before-save',
      identity_key: 'identity-before-save',
      name: 'Original',
      album_artist: 'Rarity Artist',
      tracks: [{ path: originalTrackPath, title: 'Stay' }],
    };
    const movedTrackDestination = {
      key: 'request-before-save',
      request_key: 'request-after-save',
      identity_key: 'identity-after-save',
      name: 'Destination',
      album_artist: 'Rarity Artist',
      tracks: [{ path: movedTrackPath, title: 'Move' }],
    };
    const { context } = loadHelper({ initialAlbums: [movedTrackDestination] });
    context.state.modalReleases = [liveOriginalAlbum];
    context.state.modalReleaseIndex = 0;

    const originalCardButton = new context.HTMLElement('original-card');
    originalCardButton.setAttribute('data-album-key', 'request-before-save');
    assert.strictEqual(
      context.resolveTrackModalActionAlbum(originalCardButton),
      liveOriginalAlbum,
      'the production action resolver already preserves the current remaining source album',
    );

    assert.equal(context.openTrackModalForButton(originalCardButton), true);
    assert.strictEqual(
      context.renderTrackModalReleaseAlbums.at(-1),
      liveOriginalAlbum,
      'the real card-open path must keep the original modal identity during optimistic alias churn',
    );
  });

  {
    const expectedSequentialOpenMs = 150;
    const albumsByKey = new Map([
      ['alpha', 'Album Alpha'],
      ['beta', 'Album Beta'],
    ]);
    const { context } = loadHelper({
      initialAlbums: [
        { key: 'alpha', name: 'Album Alpha', preview_only: true, tracks: [] },
        { key: 'beta', name: 'Album Beta', preview_only: true, tracks: [] },
      ],
      onFetchAlbumDetails({ indexedAlbums, url }) {
        const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
        const album = {
          key: albumKey,
          name: albumsByKey.get(albumKey),
          tracks: [{ path: `C:\\Music\\${albumKey}\\01 Track.flac` }],
        };
        indexedAlbums.set(albumKey, album);
        return {
          ok: true,
          status: 200,
          json: () => Promise.resolve({ ok: true, album }),
        };
      },
    });
    const elapsedMs = [];

    for (let index = 0; index < 12; index += 1) {
      const albumKey = index % 2 === 0 ? 'alpha' : 'beta';
      const startedAt = process.hrtime.bigint();
      context.openTrackModal({
        key: albumKey,
        name: albumsByKey.get(albumKey),
        preview_only: true,
        tracks: [],
      });
      await flushAlbumDetailsHydration();
      elapsedMs.push(Number(process.hrtime.bigint() - startedAt) / 1e6);
      context.closeTrackModal();
    }

    assert.equal(context.fetchCalls.length, 2);
    assert.equal((context.getIndexedAlbum('alpha')?.tracks || []).length, 1);
    assert.equal((context.getIndexedAlbum('beta')?.tracks || []).length, 1);
    assert.ok(
      Math.max(...elapsedMs) < expectedSequentialOpenMs,
      `expected repeated album-detail opens under ${expectedSequentialOpenMs}ms, got ${elapsedMs.map((value) => value.toFixed(2)).join(', ')}`,
    );
  }

  {
    const { context, lightboxOverlay, lightboxImage } = loadHelper();
    const activePreloader = { onload() {}, onerror() {} };
    context.state.lightbox.activePreloader = activePreloader;
    context.state.lightbox.loadToken = 3;
    context.openImageLightbox('/cover.png', 'Cover art', {
      sourceAlbumKey: 'alpha',
      items: [{ key: 'alpha', src: '/cover.png', alt: 'Cover art' }],
    });

    assert.equal(lightboxOverlay.hidden, false);
    assert.deepEqual(context.showLightboxItemCalls, [0]);
    assert.equal(context.document.body.classList.contains('modal-open'), true);

    context.closeImageLightbox();
    assert.equal(lightboxOverlay.hidden, true);
    assert.equal(lightboxImage.src, '');
    assert.equal(lightboxImage.alt, '');
    assert.equal(lightboxImage.hidden, true);
    assert.equal(lightboxImage.getAttribute('aria-hidden'), 'true');
    assert.equal(context.stopLightboxDragCalls, 1);
    assert.equal(context.state.lightbox.items.length, 0);
    assert.equal(context.state.lightbox.activePreloader, null);
    assert.equal(activePreloader.onload, null);
    assert.equal(activePreloader.onerror, null);
    assert.equal(context.state.lightbox.loadToken, 4);
    assert.equal(context.document.body.classList.contains('modal-open'), false);
  }

  test('closing Album Details paints hidden state before expensive cleanup and cancels stale cleanup after reopen', () => {
    const animationFrames = [];
    let compactCalls = 0;
    let resumeCalls = 0;
    const { context, trackModal } = loadHelper({
      scheduleBrowserAnimationFrame(callback) {
        animationFrames.push(callback);
      },
      compactCurrentViewForIdle() {
        compactCalls += 1;
      },
      virtualGrid: {
        suspendSelectedArtistCoverLoadsForUserAction() {
          return 41;
        },
        resumeSelectedArtistCoverLoadsAfterUserAction() {
          resumeCalls += 1;
        },
      },
    });

    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', tracks: [] });
    context.suspendGalleryCoverLoadsForTrackModal();
    const title = context.getTrackModalElements().title;
    title.textContent = 'Album Alpha';

    context.closeTrackModal();

    assert.equal(trackModal.hidden, true, 'close must hide the overlay synchronously');
    assert.equal(title.textContent, 'Album Alpha', 'rendered DOM must remain until the browser can paint');
    assert.equal(compactCalls, 0, 'view compaction must not block the close click');
    assert.equal(resumeCalls, 0, 'gallery cover resumption must not block the close click');
    assert.equal(animationFrames.length, 1);

    animationFrames.shift()();
    assert.equal(title.textContent, 'Album Alpha', 'cleanup must wait through the first paint opportunity');
    assert.equal(animationFrames.length, 1);

    animationFrames.shift()();
    assert.equal(title.textContent, '', 'cleanup must clear rendered state after the paint opportunity');
    assert.equal(compactCalls, 1);
    assert.equal(resumeCalls, 1);

    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', tracks: [] });
    title.textContent = 'Album Alpha';
    context.closeTrackModal();
    animationFrames.shift()();
    context.openTrackModal({ key: 'beta', name: 'Album Beta', tracks: [] });
    title.textContent = 'Album Beta';
    animationFrames.shift()();

    assert.equal(trackModal.hidden, false);
    assert.equal(title.textContent, 'Album Beta', 'stale close cleanup must not clear a reopened modal');
    assert.equal(compactCalls, 1);
  });

  {
    let resumedDeferredLoads = 0;
    const { context, trackModal } = loadHelper({
      virtualGrid: {
        scheduleDeferredGalleryCoverLoads() {
          resumedDeferredLoads += 1;
        },
      },
    });
    trackModal.hidden = false;
    context.closeTrackModal();
    assert.equal(resumedDeferredLoads, 0, 'cover scheduling must continue independently of modal close hooks');
  }

  {
    const { context, trackModal, openButton, documentListeners } = loadHelper({ utilityLoaded: true, overlayClickCloses: true });
    context.attachTrackButtons();
    context.attachModalEvents();

    trackModal.hidden = false;
    context.document.body.classList.add('modal-open');
    openButton.click();
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);

    const keydownHandlers = documentListeners.get('keydown') || [];
    keydownHandlers[0]({ key: 'Escape' });
    assert.equal(trackModal.hidden, true);
    assert.equal(context.state.modalReleases.length, 0);
    assert.equal(context.document.body.classList.contains('modal-open'), false);

    const lightboxKeydown = keydownHandlers[1];
    context.getLightboxElements().overlay.hidden = false;
    lightboxKeydown({
      key: 'ArrowRight',
      preventDefault() {},
    });
    assert.deepEqual(context.stepLightboxCalls, [1]);
  }

  {
    const { context, utilityModal, documentListeners } = loadHelper({ utilityLoaded: true });
    let activeEdit = true;
    let prevented = 0;
    context.cancelActiveSavedLoopCreation = () => {
      if (!activeEdit) return false;
      activeEdit = false;
      return true;
    };
    context.attachModalEvents();
    utilityModal.hidden = false;
    const keydown = (documentListeners.get('keydown') || [])[0];

    keydown({
      key: 'Escape',
      defaultPrevented: false,
      preventDefault() { prevented += 1; },
    });
    assert.equal(prevented, 1);
    assert.equal(context.closeUtilityModalCalls, 0, 'first Escape cancels only the active saved-loop edit');

    keydown({
      key: 'Escape',
      defaultPrevented: false,
      preventDefault() { prevented += 1; },
    });
    assert.equal(context.closeUtilityModalCalls, 1, 'the next Escape closes Settings after editing is inactive');

    keydown({
      key: 'Escape',
      defaultPrevented: true,
      preventDefault() { prevented += 1; },
    });
    assert.equal(context.closeUtilityModalCalls, 1, 'an already-consumed Escape never closes Settings');
  }

  {
    const { context } = loadHelper({ utilityLoaded: true });
    const button = new FakeHtmlElement('delegated-open-button');
    button.dataset.albumKey = 'alpha';
    button.getAttribute = (name) => (name === 'data-album-key' ? 'alpha' : '');
    const opened = context.openTrackModalForButton(button);

    assert.equal(opened, true);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
  }

  {
    const fullAlbum = {
      key: 'alpha',
      album_id: 41,
      name: 'Album Alpha',
      album_artist: 'Artist Alpha',
      tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac', title: 'Track 1' }],
    };
    const trackRows = [{ path: fullAlbum.tracks[0].path, title: 'Track 1', secondary_artist: 'feat. Guest' }];
    const { context } = loadHelper({
      initialAlbums: [fullAlbum],
      onFetchAlbumDetails: () => ({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, album: { ...fullAlbum, track_rows: trackRows } }) }),
    });
    const applied = [];
    context.applyAlbumTrackRows = (_root, rows) => applied.push(rows);
    const button = new FakeHtmlElement('selected-artist-open-button');
    button.dataset.albumKey = 'alpha';
    button.getAttribute = (name) => (name === 'data-album-key' ? 'alpha' : '');
    context.state.view.selected_artist = 'Artist Alpha';

    const opened = context.openTrackModalForButton(button);
    // INT-036: an indexed album renders at once; its one background request only adds track rows in place.
    assert.equal(opened, true);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    await flushMicrotasks();
    assert.deepEqual(context.fetchCalls.map((call) => call.url), ['/album-details?album_key=alpha&album_id=41']);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.deepEqual(JSON.parse(JSON.stringify(applied)), [trackRows]);
    assert.deepEqual(JSON.parse(JSON.stringify(context.state.modalReleases[context.state.modalReleaseIndex].track_rows)), trackRows);
  }

  {
    // FTC-COVERS-018: the gallery copy was taken before an automatic cover was applied; the album's own
    // details carry that cover, so the open page is drawn again with it, track rows included.
    const galleryCopy = {
      key: 'alpha',
      album_id: 41,
      name: 'Album Alpha',
      album_artist: 'Artist Alpha',
      tracks: [{ path: 'C:\Music\Album Alpha\01 Track.flac', title: 'Track 1' }],
    };
    const trackRows = [{ path: galleryCopy.tracks[0].path, title: 'Track 1' }];
    const details = { ...galleryCopy, cover_ref: 'cover-7', cover_selection_origin: 'automatic', track_rows: trackRows };
    for (const [label, answer, expectedCover] of [
      ['server details with the new cover', details, 'cover-7'],
      ['device-copy details', { ...details, fromDeviceCopy: true }, undefined],
    ]) {
      const { context } = loadHelper({
        initialAlbums: [galleryCopy],
        onFetchAlbumDetails: () => ({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, album: answer }) }),
      });
      const applied = [];
      context.applyAlbumTrackRows = (_root, rows) => applied.push(rows);
      const button = new FakeHtmlElement('cover-arrives-open-button');
      button.dataset.albumKey = 'alpha';
      button.getAttribute = (name) => (name === 'data-album-key' ? 'alpha' : '');
      context.state.view.selected_artist = 'Artist Alpha';
      assert.equal(context.openTrackModalForButton(button), true, label);
      await flushMicrotasks();
      const open = context.state.modalReleases[context.state.modalReleaseIndex];
      assert.equal(open.cover_ref, expectedCover, label);
      assert.deepEqual(context.renderTrackModalReleaseCalls, expectedCover ? ['alpha', 'alpha'] : ['alpha'], label);
      assert.equal(applied.length, 1, label);
    }
  }

  {
    // FTC-MBID-046: a joined bonus song's place comes only with the details. An album without any MusicBrainz or
    // Discogs data is drawn again for it: the gallery copy lists its bonus disc among the album's own songs.
    const galleryCopy = { key: 'alpha', album_id: 41, name: 'Album Alpha', album_artist: 'Artist Alpha',
      tracks: [{ path: 'C:/Music/Alpha/01.flac', title: 'One' }, { path: 'C:/Music/Bonus/01.flac', title: 'Idle' }] };
    for (const [label, mark, draws] of [
      ['a bonus disc', { joined_bonus: true, joined_position: 1, edition_disc: { number: 2, title: 'Bonus EP' } }, 2],
      ['a loose bonus song without a heading', { joined_bonus: true, joined_position: 1, section: '', release_set: true }, 2],
      ["another edition's disc", { edition_disc: { number: 2, title: '' } }, 2],
      ['no place apart', {}, 1],
    ]) {
      const trackRows = [{ path: galleryCopy.tracks[0].path, title: 'One' }, { path: galleryCopy.tracks[1].path, title: 'Idle', ...mark }];
      const { context } = loadHelper({
        initialAlbums: [galleryCopy],
        onFetchAlbumDetails: () => ({ ok: true, status: 200, json: () => Promise.resolve({ ok: true,
          album: { ...galleryCopy, album_details_loaded: true, track_rows: trackRows } }) }),
      });
      context.applyAlbumTrackRows = () => {};
      const button = new FakeHtmlElement('bonus-disc-open-button');
      button.dataset.albumKey = 'alpha';
      button.getAttribute = (name) => (name === 'data-album-key' ? 'alpha' : '');
      context.state.view.selected_artist = 'Artist Alpha';
      context.openTrackModalForButton(button);
      await flushMicrotasks();
      assert.equal(context.renderTrackModalReleaseCalls.length, draws, label);
      assert.deepEqual(JSON.parse(JSON.stringify(context.state.modalReleases[context.state.modalReleaseIndex].track_rows)),
        trackRows, label);
    }
  }

  {
    const shownCover = { key: 'alpha', album_id: 41, name: 'Album Alpha', album_artist: 'Artist Alpha',
      cover_ref: 'cover-new', tracks: [{ path: 'C:\Music\Album Alpha\01 Track.flac', title: 'Track 1' }] };
    const { context } = loadHelper({
      initialAlbums: [shownCover],
      onFetchAlbumDetails: () => ({ ok: true, status: 200, json: () => Promise.resolve({ ok: true,
        album: { ...shownCover, cover_ref: 'cover-old', track_rows: [] } }) }),
    });
    context.applyAlbumTrackRows = () => {};
    const button = new FakeHtmlElement('cover-kept-open-button');
    button.dataset.albumKey = 'alpha';
    button.getAttribute = (name) => (name === 'data-album-key' ? 'alpha' : '');
    context.state.view.selected_artist = 'Artist Alpha';
    context.openTrackModalForButton(button);
    await flushMicrotasks();
    // A cover the page already shows is never replaced by the details' copy.
    assert.equal(context.state.modalReleases[context.state.modalReleaseIndex].cover_ref, 'cover-new');
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
  }

  {
    const fullAlbum = {
      key: 'alpha',
      album_id: 9,
      name: 'Album Alpha',
      album_artist: 'Artist Alpha',
      tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac', title: 'Track 1' }],
    };
    const { context } = loadHelper({
      initialAlbums: [fullAlbum],
      onFetchAlbumDetails() {
        throw new Error('details unavailable');
      },
    });
    const button = new FakeHtmlElement('selected-artist-failed-details-button');
    button.dataset.albumKey = 'alpha';
    button.getAttribute = (name) => (name === 'data-album-key' ? 'alpha' : '');
    context.state.view.selected_artist = 'Artist Alpha';

    const opened = context.openTrackModalForButton(button);
    await flushMicrotasks();

    // An indexed selected-artist album still opens at once, without a loading shell; its
    // details then load in the background and, when that fails, the
    // gallery album stays as shown with no error.
    assert.equal(opened, true);
    assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
    assert.equal(context.fetchCalls.length, 1);
    assert.deepEqual(context.showToastCalls, []);
  }

  {
    const duplicateAlbum = {
      key: 'alpha',
      name: 'Album Alpha',
      tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac' }],
      duplicate_sources: [
        {
          folder_path: 'C:\\Music\\Album Alpha',
          tracks: [{ path: 'C:\\Music\\Album Alpha\\01 Track.flac', album: 'Album Alpha' }],
        },
        {
          folder_path: 'D:\\Mirror\\Album Alpha',
          tracks: [{ path: 'D:\\Mirror\\Album Alpha\\01 Track.flac', album: 'ALBUM ÄLPHA' }],
        },
      ],
    };
    const { context } = loadHelper({
      initialAlbums: [duplicateAlbum],
    });
    context.state.modalReleases = [duplicateAlbum];
    context.state.modalDuplicateSourceIndices = { alpha: 0 };
    context.getTrackModalDuplicateSourceIndex = (album, duplicateSources) => {
      const sourceIndex = Number(context.state.modalDuplicateSourceIndices[album.key]);
      return Number.isInteger(sourceIndex) && sourceIndex >= 0 && sourceIndex < duplicateSources.length
        ? sourceIndex
        : 0;
    };
    const button = new FakeHtmlElement('duplicate-folder-button');
    button.getAttribute = (name) => {
      if (name === 'data-album-key') return 'alpha';
      return '';
    };

    const firstSourceAlbum = context.resolveTrackModalDuplicateSourceAlbum(button);
    context.state.modalDuplicateSourceIndices.alpha = 1;
    const secondSourceAlbum = context.resolveTrackModalDuplicateSourceAlbum(button);

    assert.equal(firstSourceAlbum.key, 'alpha');
    assert.equal(secondSourceAlbum.key, 'alpha');
    assert.deepEqual(
      firstSourceAlbum.tracks.map((track) => track.path),
      ['C:\\Music\\Album Alpha\\01 Track.flac'],
    );
    assert.deepEqual(
      secondSourceAlbum.tracks.map((track) => track.path),
      ['D:\\Mirror\\Album Alpha\\01 Track.flac'],
    );
    assert.deepEqual(
      [firstSourceAlbum, secondSourceAlbum].map((album) => album.tracks[0].album),
      ['Album Alpha', 'ALBUM ÄLPHA'],
    );
    assert.deepEqual(
      Array.from(secondSourceAlbum.open_directory_paths),
      ['D:\\Mirror\\Album Alpha'],
    );
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});


test('switching a preview edition hydrates tracks without reordering or relabeling the open release tabs', async () => {
  const original = {key:'original', name:'Original album', tabLabel:'Original - 1998', tracks:[{path:'original-track'}]};
  const preview = {key:'edition', name:'Different edition name', preview_only:true, tracks:[], tabLabel:'Anniversary - 2018'};
  const hydrated = {...preview, preview_only:false, tracks:[{path:'edition-track'}]};
  const {context} = loadHelper({initialAlbums:[original, preview], fetchedAlbum:hydrated});
  context.state.modalReleases = [original, preview];
  context.openTrackModal(preview, {releaseSet:{releases:[original, preview], selectedIndex:1}});
  await flushMicrotasks();
  assert.deepEqual(Array.from(context.state.modalReleases, release=>release.key), ['original','edition']);
  assert.deepEqual(Array.from(context.state.modalReleases, release=>release.tabLabel), ['Original - 1998','Anniversary - 2018']);
  assert.equal(context.state.modalReleaseIndex, 1);
  assert.equal(context.renderTrackModalReleaseAlbums.at(-1).tracks[0].path, 'edition-track');
});

for (const interruption of ['cancel', 'pinch', 'zoom', 'close', 'remaining-touch', 'desktop']) {
  test(`mobile artwork swipe does not navigate after ${interruption}`, () => {
    const { context, lightboxOverlay } = lightboxFocusHarness();
    context.usesMobilePageLayout = () => interruption !== 'desktop';
    context.openImageLightbox('/cover.png', 'Cover');
    const point = (x, y) => ({ clientX: x, clientY: y });
    lightboxOverlay.dispatchEvent('touchstart', { touches: [point(200, 100)] });
    if (interruption === 'cancel') lightboxOverlay.dispatchEvent('touchcancel', {});
    if (interruption === 'pinch') {
      lightboxOverlay.dispatchEvent('touchmove', { touches: [point(180, 100), point(240, 100)] });
      lightboxOverlay.dispatchEvent('touchmove', { touches: [point(150, 100)] });
    }
    if (interruption === 'zoom') {
      context.state.lightbox.zoom = 2;
      lightboxOverlay.dispatchEvent('touchmove', { touches: [point(150, 100)] });
      context.state.lightbox.zoom = 1;
    }
    if (interruption === 'close') context.closeImageLightbox();
    let prevented = 0;
    const end = {
      touches: interruption === 'remaining-touch' ? [point(240, 100)] : [],
      changedTouches: [point(80, 100)],
      preventDefault() { prevented += 1; },
    };
    lightboxOverlay.dispatchEvent('touchend', end);
    lightboxOverlay.dispatchEvent('touchend', { ...end, touches: [] });
    assert.deepEqual(context.stepLightboxCalls, []);
    assert.equal(prevented, 0, 'rejected gestures retain native scrolling');
  });
}

// Regression: a gallery album carries its tracks but not the details the server
// adds (MusicBrainz type, Series / Featured In, a.k.a. titles), so details opened from an
// artist's gallery showed "ALBUM" and no series while search results showed both.
test('a gallery album with its tracks opens at once, then takes the server details', async () => {
  const details = {
    key: 'alpha', name: 'Album Alpha', tracks: [{ path: 'C:\Music\Alpha\01.flac' }],
    musicbrainz_release: { type_label: 'Live', alternative_titles: ['Альфа'] },
    musicbrainz_series: [{ mbid: 's1', name: 'Pitchfork: 10/10', kind: 'series' }],
  };
  const { context } = loadHelper({ fetchedAlbum: details });
  const galleryAlbum = { key: 'alpha', album_id: 7, name: 'Album Alpha', tracks: [{ path: 'C:\Music\Alpha\01.flac' }] };

  context.openTrackModal(galleryAlbum);
  assert.equal(context.renderTrackModalReleaseAlbums[0].key, 'alpha', 'no loading shell: the gallery album renders at once');
  assert.equal(context.renderTrackModalReleaseAlbums[0].musicbrainz_release, undefined);
  await flushMicrotasks();

  assert.equal(context.fetchCalls.length, 1);
  assert.match(context.fetchCalls[0].url, /^\/album-details\?album_key=alpha&album_id=7$/, 'by the card\'s own id');
  const shown = context.renderTrackModalReleaseAlbums.at(-1);
  assert.equal(shown.musicbrainz_release.type_label, 'Live');
  assert.equal(shown.musicbrainz_series[0].name, 'Pitchfork: 10/10');
  assert.equal(context.state.modalReleases[context.state.modalReleaseIndex], shown);

  // Details already loaded: reopening asks nothing more.
  context.openTrackModal(shown);
  await flushMicrotasks();
  assert.equal(context.fetchCalls.length, 1);
});

// Only the details name a song that belongs to another album. An album with no MusicBrainz or Discogs
// data took its track rows in place, so the song's mark was never drawn.
test('details that mark a song the gallery album does not are drawn, with no MusicBrainz data at all', async () => {
  const tracks = [{ path: 'own', is_problematic: true, problem_reasons: ['Missing year'] }, { path: 'joined', is_problematic: false }];
  const details = { key: 'alpha', name: 'Album Alpha', tracks: [
    tracks[0], { path: 'joined', is_problematic: true, problem_reasons: ['Belongs to Album Beta'] }] };
  const { context } = loadHelper({ fetchedAlbum: details });

  context.openTrackModal({ key: 'alpha', album_id: 7, name: 'Album Alpha', tracks });
  const renders = context.renderTrackModalReleaseAlbums.length;
  await flushMicrotasks();

  assert.equal(context.renderTrackModalReleaseAlbums.length, renders + 1, 'drawn once more, with the mark');
  const shown = context.renderTrackModalReleaseAlbums.at(-1);
  assert.deepEqual(Array.from(shown.tracks[1].problem_reasons), ['Belongs to Album Beta']);
  assert.equal(context.state.modalReleases[context.state.modalReleaseIndex], shown);
});

test('details whose song marks the gallery album already shows draw nothing again', async () => {
  const tracks = [{ path: 'own', is_problematic: true, problem_reasons: ['Missing year'] }, { path: 'other', is_problematic: false }];
  const { context } = loadHelper({ fetchedAlbum: { key: 'alpha', name: 'Album Alpha', tracks: tracks.map((track) => ({ ...track })) } });

  context.openTrackModal({ key: 'alpha', album_id: 7, name: 'Album Alpha', tracks });
  const renders = context.renderTrackModalReleaseAlbums.length;
  await flushMicrotasks();

  assert.equal(context.fetchCalls.length, 1);
  assert.equal(context.renderTrackModalReleaseAlbums.length, renders, 'nothing is redrawn');
});

// A first-paint card carries no album id; its key alone can name several releases, so it asks
// nothing until it is opened again from the loaded gallery (FTC-ALBUM-DETAILS-029).
test('a gallery album without its own id opens at once and asks no details by key alone', async () => {
  const { context } = loadHelper();
  context.openTrackModal({ key: 'alpha', name: 'Album Alpha', tracks: [{ path: 'a' }] });
  await flushMicrotasks();
  assert.equal(context.renderTrackModalReleaseAlbums[0].key, 'alpha');
  assert.equal(context.fetchCalls.length, 0);
});

// Details cached before a move still list the moved track; the gallery album already shows
// the album without it, and stays as shown (suspected in FTC-TAGS-015's 17-for-16 editor).
test('gallery album details with other tracks than the open album never replace it', async () => {
  const stale = { key: 'alpha', name: 'Album Alpha', tracks: [{ path: 'a' }, { path: 'moved' }],
    musicbrainz_release: { type_label: 'Live' } };
  const { context } = loadHelper({ fetchedAlbum: stale });
  const galleryAlbum = { key: 'alpha', album_id: 7, name: 'Album Alpha', tracks: [{ path: 'a' }] };

  context.openTrackModal(galleryAlbum);
  const renders = context.renderTrackModalReleaseAlbums.length;
  await flushMicrotasks();

  assert.equal(context.fetchCalls.length, 1);
  assert.equal(context.renderTrackModalReleaseAlbums.length, renders, 'nothing is redrawn');
  assert.deepEqual(Array.from(context.state.modalReleases[context.state.modalReleaseIndex].tracks, (track) => track.path), ['a']);
  // Edit Tags takes the open album's tracks: the moved track is never edited from here.
  const editButton = { dataset: {}, getAttribute: () => null, closest: () => null };
  assert.deepEqual(Array.from(context.resolveTrackModalActionAlbum(editButton).tracks, (track) => track.path), ['a']);
});

test('gallery album details that arrive after the modal closed or moved on are dropped', async () => {
  let resolveDetails;
  const { context, trackModal } = loadHelper({
    onFetchAlbumDetails: () => new Promise((resolve) => { resolveDetails = resolve; }),
  });
  context.openTrackModal({ key: 'alpha', album_id: 7, name: 'Album Alpha', tracks: [{ path: 'a' }] });
  const renders = context.renderTrackModalReleaseAlbums.length;
  trackModal.hidden = true;
  resolveDetails({ ok: true, status: 200, json: async () => ({ ok: true, album: {
    key: 'alpha', name: 'Album Alpha', tracks: [{ path: 'a' }], musicbrainz_release: { type_label: 'Live' } } }) });
  await flushMicrotasks();
  assert.equal(context.renderTrackModalReleaseAlbums.length, renders, 'a closed modal is not reopened');
  // A missing album has no details to load.
  context.openTrackModal({ key: 'gone', album_id: 8, name: 'Gone', tracks: [], inventory_status: 'missing' });
  await flushMicrotasks();
  assert.equal(context.fetchCalls.length, 1);
});

test('gallery album details land only on the album still open and keep its edition tab label', async () => {
  const pending = new Map();
  const { context } = loadHelper({
    onFetchAlbumDetails: ({ url }) => new Promise((resolve) => { pending.set(url.match(/album_key=(\w+)/)[1], resolve); }),
  });
  const answer = (key) => pending.get(key)({ ok: true, status: 200, json: async () => ({ ok: true, album: {
    key, name: key, tracks: [{ path: key }], musicbrainz_release: { type_label: 'Live' } } }) });
  context.getAlbumReleaseSet = (album) => ({ releases: [{ ...album, tabLabel: 'Deluxe' }], selectedIndex: 0 });

  context.openTrackModal({ key: 'alpha', album_id: 1, name: 'alpha', tracks: [{ path: 'alpha' }] });
  context.openTrackModal({ key: 'beta', album_id: 2, name: 'beta', tracks: [{ path: 'beta' }] });
  answer('alpha');
  await flushMicrotasks();
  assert.equal(context.state.modalReleases[0].key, 'beta', 'the superseded album is not shown');
  assert.equal(context.renderTrackModalReleaseAlbums.at(-1).musicbrainz_release, undefined);

  answer('beta');
  await flushMicrotasks();
  const shown = context.renderTrackModalReleaseAlbums.at(-1);
  assert.equal(shown.musicbrainz_release.type_label, 'Live');
  assert.equal(shown.tabLabel, 'Deluxe');
});

test('visible gallery cards preload the extra selected covers Album Details shows behind the main cover', async () => {
  // Owner 2026-11-16: "when opening an album with 3 covers set in the artbox, those covers take some time to
  // load ... I would prefer their previews to also load while user is in the gallery".
  const { context } = loadHelper({
    initialAlbums: [{
      key: 'holy war', name: 'Holy War', selected_covers_loaded: true,
      selected_covers: [
        { selection_id: 'one', image_url: '/cover?library_id=1&album_id=7&selection_id=one' },
        { selection_id: 'two', image_url: '/cover?library_id=1&album_id=7&selection_id=two' },
        { selection_id: 'three', image_url: '/cover?library_id=1&album_id=7&selection_id=three' },
      ],
    }],
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'album-details-components.js'), 'utf8'), context);
  const loaded = [];
  context.Image = class { set src(value) { loaded.push({ src: value, priority: this.fetchPriority }); } };
  const scrollEl = new context.HTMLElement('scroll');
  scrollEl.getBoundingClientRect = () => ({ top: 0, bottom: 500, width: 400, height: 500 });
  const button = new context.HTMLElement('holy-war-button');
  button.setAttribute('data-album-key', 'holy war');
  button.getBoundingClientRect = () => ({ top: 20, bottom: 60, width: 200, height: 40 });
  const containerEl = new context.HTMLElement('artist-groups');
  containerEl.querySelectorAll = (selector) => (
    selector === '.album-title-button[data-open-tracklist="1"][data-album-key]' ? [button] : []
  );

  // Owner 2026-11-22: "2nfd and 3rd cover choices can load in the background after that": after the cards' covers.
  let cardsLoaded;
  let idle = false;
  const cardCovers = new Promise((resolve) => { cardsLoaded = resolve; });
  context.galleryCoverLoadScheduler = { isForegroundIdle: () => idle, whenForegroundIdle: () => cardCovers };

  context.preloadVisibleAlbumDetailsCovers(containerEl, scrollEl);
  context.preloadVisibleAlbumDetailsCovers(containerEl, scrollEl);
  await Promise.resolve();
  assert.deepEqual(loaded, [], 'no extra cover loads while a card still waits for its own');
  idle = true;
  cardsLoaded();
  await new Promise((resolve) => setImmediate(resolve));

  // The rear covers (not the main one), at the exact URL Album Details renders, once each, low priority.
  assert.deepEqual(loaded.map((item) => item.src), [
    '/cover?library_id=1&album_id=7&selection_id=two&size=480',
    '/cover?library_id=1&album_id=7&selection_id=three&size=480',
  ]);
  assert.ok(loaded.every((item) => item.priority === 'low'));
  context.ButtonComponent = { renderActionButton: () => '' };
  const stack = context.buildAlbumDetailsCoverStackHtml({
    frontHtml: '<img>', albumName: 'Holy War',
    slots: context.getIndexedAlbum('holy war').selected_covers,
  });
  loaded.forEach((item) => assert.ok(stack.includes(item.src.replace(/&/g, '&amp;')) || stack.includes(item.src)));
});

// Owner 2026-12-09 (FTC-COVERS-067): a picture already on the page is never fetched again. The gallery behind an open
// Album Details redraws after a save and asked again for the rear covers the stack already showed.
test('visible gallery cards never preload a selected cover whose picture is already on the page', async () => {
  const { context } = loadHelper({
    initialAlbums: [{
      key: 'holy war', name: 'Holy War', selected_covers_loaded: true,
      selected_covers: ['one', 'two', 'three'].map((id) => ({
        selection_id: id, image_url: `/cover?library_id=1&album_id=7&selection_id=${id}`,
      })),
    }],
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'album-details-components.js'), 'utf8'), context);
  const loaded = [];
  context.Image = class { set src(value) { loaded.push(value); } };
  context.URL = URL;
  context.location = { href: 'http://album-haven.test/' };
  // Album Details shows the second cover's preview; the third is not on the page.
  context.document.images = [
    { currentSrc: 'http://album-haven.test/cover?library_id=1&album_id=7&selection_id=two&size=480', src: '' },
  ];
  context.galleryCoverLoadScheduler = { isForegroundIdle: () => true, whenForegroundIdle: () => Promise.resolve() };
  const scrollEl = new context.HTMLElement('scroll');
  scrollEl.getBoundingClientRect = () => ({ top: 0, bottom: 500, width: 400, height: 500 });
  const button = new context.HTMLElement('holy-war-button');
  button.setAttribute('data-album-key', 'holy war');
  button.getBoundingClientRect = () => ({ top: 20, bottom: 60, width: 200, height: 40 });
  const containerEl = new context.HTMLElement('artist-groups');
  containerEl.querySelectorAll = (selector) => (
    selector === '.album-title-button[data-open-tracklist="1"][data-album-key]' ? [button] : []
  );

  context.preloadVisibleAlbumDetailsCovers(containerEl, scrollEl);

  assert.deepEqual(loaded, ['/cover?library_id=1&album_id=7&selection_id=three&size=480']);
});

// FTC-COVERS-067: a rear card that now shows another selected cover loads its picture off the page, then takes it.
// That picture is on its way to the page: preloading it too fetched it a second time, and the card then showed it.
test('visible gallery cards never preload a selected cover a rear card is loading to show', async () => {
  const { context } = loadHelper({
    initialAlbums: [{
      key: 'holy war', name: 'Holy War', selected_covers_loaded: true,
      selected_covers: ['one', 'two', 'three'].map((id) => ({
        selection_id: id, image_url: `/cover?library_id=1&album_id=7&selection_id=${id}`,
      })),
    }],
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'album-details-components.js'), 'utf8'), context);
  const loaded = [];
  context.Image = class { set src(value) { loaded.push(value); } };
  context.URL = URL;
  context.location = { href: 'http://album-haven.test/' };
  context.document.images = [
    { currentSrc: 'http://album-haven.test/cover?library_id=1&album_id=7&selection_id=two&size=480', src: '' },
  ];
  // The rear card that showed another cover keeps its picture while the third cover's preview loads off the page.
  const next = {
    src: 'http://album-haven.test/cover?library_id=1&album_id=7&selection_id=three&size=480',
    currentSrc: '',
    replaceWith() {},
    removeAttribute() {},
    decode: () => new Promise(() => {}),
  };
  const rear = {
    getAttribute: (name) => (name === 'data-album-details-cover-index' ? '2' : 'three'),
    querySelector: () => next,
  };
  context.keepAlbumDetailsRearPictures(
    { 2: { image: { replaceWith() {} }, selectionId: 'old' } },
    { querySelectorAll: () => [rear] },
  );
  context.galleryCoverLoadScheduler = { isForegroundIdle: () => true, whenForegroundIdle: () => Promise.resolve() };
  const scrollEl = new context.HTMLElement('scroll');
  scrollEl.getBoundingClientRect = () => ({ top: 0, bottom: 500, width: 400, height: 500 });
  const button = new context.HTMLElement('holy-war-button');
  button.setAttribute('data-album-key', 'holy war');
  button.getBoundingClientRect = () => ({ top: 20, bottom: 60, width: 200, height: 40 });
  const containerEl = new context.HTMLElement('artist-groups');
  containerEl.querySelectorAll = (selector) => (
    selector === '.album-title-button[data-open-tracklist="1"][data-album-key]' ? [button] : []
  );

  context.preloadVisibleAlbumDetailsCovers(containerEl, scrollEl);

  assert.deepEqual(loaded, []);
});

// Settled visible cards prefetch as on main: only the first TRACK_MODAL_SPECULATIVE_PREWARM_LIMIT, so
// the other visible albums are asked for only on hover or click (FTC-IAR-W13/W26).
function visiblePrewarmFixture({ visibleCount, offscreenCount = 0 }) {
  const keys = Array.from({ length: visibleCount + offscreenCount }, (_v, index) => `album-${index}`);
  const pending = new Map();
  let inFlight = 0;
  let maxInFlight = 0;
  const { context } = loadHelper({
    initialAlbums: keys.map((key) => ({ key, name: key, preview_only: true, tracks: [], cover_ref: `${key}.jpg` })),
    onFetchAlbumDetails({ url, requestOptions }) {
      const albumKey = new URL(`http://localhost${url}`).searchParams.get('album_key');
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      return new Promise((resolve, reject) => {
        const settle = () => { inFlight -= 1; pending.delete(albumKey); };
        pending.set(albumKey, () => {
          settle();
          resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({
              ok: true,
              album: { key: albumKey, name: albumKey, preview_only: false, tracks: [{ path: `/music/${albumKey}/01.flac` }] },
            }),
          });
        });
        requestOptions.signal?.addEventListener('abort', () => {
          settle();
          const error = new Error('aborted');
          error.name = 'AbortError';
          reject(error);
        }, { once: true });
      });
    },
  });
  const scrollEl = new context.HTMLElement('scroll');
  scrollEl.getBoundingClientRect = () => ({ top: 0, bottom: 1000, width: 1600, height: 1000 });
  const buttons = keys.map((key, index) => {
    const button = new context.HTMLElement(`${key}-button`);
    button.setAttribute('data-album-key', key);
    const top = index < visibleCount ? 10 + index : 5000 + index * 300;
    button.getBoundingClientRect = () => ({ top, bottom: top + 40, width: 200, height: 40 });
    return button;
  });
  let scannedButtons = 0;
  const containerEl = new context.HTMLElement('artist-groups');
  containerEl.querySelectorAll = (selector) => {
    if (selector !== '.album-title-button[data-open-tracklist="1"][data-album-key]') return [];
    return {
      * [Symbol.iterator]() {
        for (const button of buttons) {
          scannedButtons += 1;
          yield button;
        }
      },
    };
  };
  const drain = async () => {
    for (let round = 0; round < keys.length + 5 && pending.size; round += 1) {
      Array.from(pending.values()).forEach((resolve) => resolve());
      await flushMicrotasks();
    }
  };
  return {
    context, containerEl, scrollEl, pending, drain,
    stats: () => ({ maxInFlight, scannedButtons }),
    fetchedKeys: () => context.fetchCalls.map((call) => new URL(`http://localhost${call.url}`).searchParams.get('album_key')),
  };
}

test('visible-card prefetch loads only the first two settled visible cards, low priority', async () => {
  const fixture = visiblePrewarmFixture({ visibleCount: 12, offscreenCount: 400 });
  const { context, containerEl, scrollEl } = fixture;

  context.queueVisibleTrackModalAlbumDetailsPrewarm(containerEl, scrollEl);
  assert.equal(context.fetchCalls.length, 2, 'only two speculative requests start at once');
  await fixture.drain();

  assert.deepEqual(fixture.fetchedKeys(), ['album-0', 'album-1'],
    'the first two visible cards are prefetched once, and no other visible or off-screen card is');
  assert.equal(fixture.stats().maxInFlight, 2);
  assert.ok(fixture.stats().scannedButtons <= 2, 'the visible scan stops at the first two cards');
  assert.ok(context.fetchCalls.every((call) => call.requestOptions.priority === 'low' && call.requestOptions.signal));

  // Prefetched albums open from memory; the third visible album asks the server on its click.
  context.openTrackModal(context.getIndexedAlbum('album-0'));
  context.openTrackModal(context.getIndexedAlbum('album-1'));
  assert.equal(context.fetchCalls.length, 2, 'prefetched details must survive until the user opens them');
  context.openTrackModal(context.getIndexedAlbum('album-2'));
  assert.equal(context.fetchCalls.length, 3, 'a visible album never prefetched is asked for when opened');
});

test('while the Problematic Files list loads, a clicked album is asked for at once and preloads wait', async () => {
  const fixture = visiblePrewarmFixture({ visibleCount: 6 });
  const { context, containerEl, scrollEl } = fixture;
  let settleList;
  context.state.utility = { loading: true, loadPromise: new Promise((resolve) => { settleList = resolve; }) };

  context.queueVisibleTrackModalAlbumDetailsPrewarm(containerEl, scrollEl);
  assert.deepEqual(fixture.fetchedKeys(), [], 'visible cards wait');
  context.openTrackModal(context.getIndexedAlbum('album-1'));
  assert.deepEqual(fixture.fetchedKeys(), ['album-1'], 'the click does not');

  context.state.utility.loading = false;
  settleList();
  await flushMicrotasks();
  assert.deepEqual(fixture.fetchedKeys(), ['album-1', 'album-0'], 'the opened album is not asked for twice');
});

test('a held preload is dropped by a scroll, and stays held when the list is read again', async () => {
  const fixture = visiblePrewarmFixture({ visibleCount: 6 });
  const { context, containerEl, scrollEl } = fixture;
  const settle = [];
  const listLoad = () => ({ loading: true, loadPromise: new Promise((resolve) => { settle.push(resolve); }) });
  context.state.utility = listLoad();
  context.queueTrackModalAlbumDetailsPrewarm('album-5');
  context.clearQueuedTrackModalAlbumDetailsPrewarms();
  context.queueVisibleTrackModalAlbumDetailsPrewarm(containerEl, scrollEl);

  context.state.utility = listLoad();
  settle[0]();
  await flushMicrotasks();
  assert.deepEqual(fixture.fetchedKeys(), [], 'the newer list read holds them on');

  context.state.utility.loading = false;
  settle[1]();
  await flushMicrotasks();
  assert.deepEqual(fixture.fetchedKeys(), ['album-0', 'album-1']);
});

test('hovered cards queue behind the two speculative requests and drain in latest-first order', async () => {
  const fixture = visiblePrewarmFixture({ visibleCount: 6 });
  const { context } = fixture;

  ['album-0', 'album-1', 'album-2', 'album-3'].forEach((key) => context.queueTrackModalAlbumDetailsPrewarm(key));
  assert.equal(context.fetchCalls.length, 2);
  await fixture.drain();

  assert.deepEqual(fixture.fetchedKeys(), ['album-0', 'album-1', 'album-3', 'album-2']);
  assert.equal(fixture.stats().maxInFlight, 2);
});

test('a new settled range replaces queued prefetches and navigation cancels them', async () => {
  const fixture = visiblePrewarmFixture({ visibleCount: 10 });
  const { context, containerEl, scrollEl, pending } = fixture;

  context.queueVisibleTrackModalAlbumDetailsPrewarm(containerEl, scrollEl);
  assert.equal(context.fetchCalls.length, 2);

  context.cancelTrackModalAlbumDetailsPrewarms();
  await flushMicrotasks();
  assert.equal(pending.size, 0, 'navigation aborts in-flight prefetches');
  await fixture.drain();
  assert.equal(context.fetchCalls.length, 2, 'navigation drops queued prefetches instead of sending them later');

  ['album-2', 'album-3', 'album-4'].forEach((key) => context.queueTrackModalAlbumDetailsPrewarm(key));
  context.clearQueuedTrackModalAlbumDetailsPrewarms();
  await fixture.drain();
  assert.equal(context.fetchCalls.length, 4, 'a scroll drops the queue; only in-flight requests finish');
});

// FTC-COVERS-014: a card clicked before its details answered. An <img> given the card's address requests the same
// cover a second time.
for (const heldCover of ['blob:gallery-card-cover', '']) {
  test(`the loading shell never requests the card's cover address itself (${heldCover ? 'held' : 'not held'} by the preview cache)`, () => {
    let loadsAtSuspension = null;
    const { context, trackModalCover } = loadHelper({
      heldCover,
      onFetchAlbumDetails: () => new Promise(() => {}),
      virtualGrid: { suspendSelectedArtistCoverLoadsForUserAction() { loadsAtSuspension = context.coverLoads.length; return 7; } },
    });
    const image = new FakeHtmlElement('loading-cover');
    trackModalCover.querySelector = selector => (selector === '.track-modal-cover-visual img' ? image : null);

    context.openTrackModal({
      key: 'alpha', name: 'Album Alpha', album_artist: 'Artist', year: '1999', preview_only: true, cover_ref: 'alpha.jpg',
    });

    assert.equal(context.getTrackModalElements().title.textContent, 'Artist - Album Alpha - 1999');
    const [html] = trackModalCover.innerHTML.match(/<img[^>]*>/);
    assert.equal((html.match(/ src="([^"]*)"/) || [])[1] || '', heldCover);
    assert.match(html, / data-production-cover-src="\/cover\.png"/, 'the details\' render reuses this image by its address');
    assert.doesNotMatch(trackModalCover.innerHTML, /Loading cover art/);
    assert.deepEqual(context.coverLoads, heldCover ? [] : [{ image, coverSrc: '/cover.png' }]);
    assert.equal(loadsAtSuspension, 0, 'the suspension cancels loads under way, so the shell starts its own after it');
    assert.deepEqual(context.retainedCovers, heldCover ? [{ image, objectUrl: heldCover }] : []);
  });
}

test('a trackless details answer is never kept, so the next open asks again (FTC-ALBUM-DETAILS-021)', async () => {
  // After some Artist edits the server briefly answers an album with no rows until its relation projection
  // publishes; a prefetch caught in that window must not keep Album Details empty afterwards.
  const preview = { key: 'window-album', request_key: 'window-album', name: 'Window Album', preview_only: true, tracks: [] };
  const empty = { ...preview, preview_only: false, tracks: [] };
  const full = { ...preview, preview_only: false, tracks: [{ path: 'one', title: 'One' }] };
  const responses = [];
  const { context } = loadHelper({
    initialAlbums: [preview], inventoryMutationRevision: 3,
    onFetchAlbumDetails: () => new Promise(resolve => responses.push(resolve)),
  });
  const prefetch = context.loadTrackModalAlbumDetails(preview.key, { speculative: true });
  responses[0]({ ok: true, status: 200, json: async () => ({ ok: true, album: empty }) });
  await prefetch;
  assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), null);
  assert.notEqual(context.state.gallery.albumIndex.get(preview.key), empty);
  const open = context.loadTrackModalAlbumDetails(preview.key);
  assert.equal(responses.length, 2, 'opening the album asks the server again');
  responses[1]({ ok: true, status: 200, json: async () => ({ ok: true, album: full }) });
  assert.equal(await open, full);
  assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), full);
});

test('a missing album is still kept although it has no tracks', async () => {
  const preview = { key: 'gone-album', request_key: 'gone-album', name: 'Gone Album', preview_only: true, tracks: [] };
  const missing = { ...preview, preview_only: false, tracks: [], inventory_status: 'missing' };
  const { context } = loadHelper({
    initialAlbums: [preview], inventoryMutationRevision: 3,
    onFetchAlbumDetails: async () => ({ ok: true, status: 200, json: async () => ({ ok: true, album: missing }) }),
  });
  assert.equal(await context.loadTrackModalAlbumDetails(preview.key), missing);
  assert.equal(context.getCachedHydratedTrackModalAlbum(preview.key), missing);
});

test('release candidate cache follows changes to the manual version family', () => {
  const album = { key: 'artist::album', name: 'Album', album_artist: 'Artist', preview_only: false,
    tracks: [{ path: 'one.flac' }], release_candidate_family_keys: ['artist::album'] };
  const { context } = loadHelper({ initialAlbums: [album] });
  context.getManualVersionFamilyKeys = () => new Set([album.key]);
  context.cacheHydratedTrackModalAlbum(album.key, album);
  assert.equal(context.getCachedHydratedTrackModalAlbum(album.key), album);
  context.getManualVersionFamilyKeys = () => new Set([album.key, 'artist::bonus']);
  assert.equal(context.getCachedHydratedTrackModalAlbum(album.key), null);
});

// Request-capture contract (tests/ci/bounded-interactions.json): repeated Album Details opens
// share one /album-details request and the cached result; a rejected album_id adds one retry.
const { measureInteractionContract } = require('../helpers/request-capture');

test('request capture: Album Details opens fetch /album-details once per album', async () => {
  const id = 'js:runtime/track-modal-lightbox-helpers.js#fetchTrackModalAlbumDetails';
  await measureInteractionContract(id, {
    setup: opens => ({
      opens,
      ...loadHelper({
        onFetchAlbumDetails: ({ url }) => (url.includes('album_id=')
          ? { ok: false, status: 400, json: () => Promise.resolve({ ok: false, error: 'Unsupported album-details query parameter', unsupported_parameters: ['album_id'] }) }
          : { ok: true, status: 200, json: () => Promise.resolve({ ok: true, album: { key: new URL(url, 'http://localhost').searchParams.get('album_key'), tracks: [{ path: 'track.mp3' }] } }) }),
      }),
    }),
    async act({ context, opens }, pass) {
      const before = context.fetchCalls.length;
      const loadMany = albumKey => Promise.all(Array.from({ length: opens }, () => context.loadTrackModalAlbumDetails(albumKey)));
      await loadMany('alpha');
      await loadMany('alpha');
      await context.loadTrackModalAlbumDetails('beta', { albumId: 7 });
      const urls = context.fetchCalls.slice(before).map(call => call.url);
      if (pass === 1) assert.deepEqual(urls, ['/album-details?album_key=alpha', '/album-details?album_key=beta&album_id=7', '/album-details?album_key=beta']);
      return { requests: urls };
    },
  });
});

// With the server down, Album Details kept "Loading album details..." forever.
for (const [cause, fail] of [
  ['no answer at all', () => { throw new TypeError('Failed to fetch'); }],
  // A gateway's answer is Offline only once health checks in a row fail to connect too (2026-12-05).
  ['a gateway answering for it (530) and health checks that fail to connect', ({ url }) => {
    if (url === '/health') throw new TypeError('Failed to fetch');
    return { ok: false, status: 530, json: async () => { throw new SyntaxError('not JSON'); } };
  }],
]) {
  test(`IAR-W10: album details that cannot reach the server stop loading and say so (${cause})`, async () => {
    const { context } = loadHelper({ onFetchAlbumDetails: fail });
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'offline-notice.js'), 'utf8'), context);
    const elements = context.getTrackModalElements();

    context.openTrackModal({ key: 'alpha', name: 'Album Alpha', album_artist: 'Chris Buck', preview_only: true });
    assert.match(elements.list.innerHTML, /Loading album details/);
    await flushMicrotasks();
    // The confirming health checks are a moment apart.
    for (let turn = 0; turn < 300 && /Loading album details/.test(elements.list.innerHTML); turn += 1) {
      await new Promise(resolve => setTimeout(resolve, 10));
    }

    assert.doesNotMatch(elements.list.innerHTML, /Loading album details|library-loader-spinner/);
    assert.match(elements.list.innerHTML, /data-offline-notice="message"/);
    assert.doesNotMatch(elements.list.innerHTML, /on-page-alert/, 'plain text, never the yellow alert');
    assert.match(elements.cover.innerHTML, /data-album-artbox-state="offline"/);
    assert.match(elements.list.innerHTML, /<p class="offline-notice__title"><span class="offline-notice__cloud">.*<\/span>Server unavailable<\/p>/);
    assert.match(elements.list.innerHTML, /<p class="offline-notice__text">Can(&#39;|')t reach the server to load the details, try again later<\/p>/);
    assert.equal(elements.subtitle.textContent, '');
    assert.doesNotMatch(elements.cover.innerHTML, /Loading cover art/);
    assert.match(elements.title.textContent, /Album Alpha/, 'the album asked for stays named');
    assert.deepEqual(context.showToastCalls, []);
  });
}

// Album Details kept "Offline" after the network returned, even when reopened.
test('IAR-W15: open Album Details showing Offline loads its album by itself once the server answers again', async () => {
  let online = false;
  const album = { key: 'alpha', name: 'Album Alpha', album_artist: 'Chris Buck', preview_only: true };
  const { context } = loadHelper({
    onFetchAlbumDetails: () => {
      if (!online) throw new TypeError('Failed to fetch');
      return { ok: true, status: 200, json: async () => ({ ok: true, album: { ...album, preview_only: false, tracks: [{ title: 'One', path: 'a.mp3' }] } }) };
    },
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'offline-notice.js'), 'utf8'), context);
  const elements = context.getTrackModalElements();
  context.openTrackModal(album);
  await flushMicrotasks();
  assert.match(elements.list.innerHTML, /data-offline-notice/);
  assert.equal(context.isServerUnreachable(), true);

  online = true;
  context.noteServerReachable();
  await flushMicrotasks();

  assert.doesNotMatch(elements.list.innerHTML, /data-offline-notice/);
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha'], 'the album is shown, loaded');
});

// Already offline, an album opened shows Offline at once rather than loading rows while its request waits.
// Owner (2026-12-06): the device offline says Offline; an online device the server does not answer
// says Server unavailable.
for (const [name, onLine, title, detail] of [
  ['the device offline', false, 'Offline', /Can(&#39;|')t load the details, check your network or try again later/],
  ['the server unavailable', true, 'Server unavailable', /Can(&#39;|')t reach the server to load the details, try again later/],
]) {
  test(`an album opened while the page already knows ${name} says so at once, before its request answers`, async () => {
    const album = { key: 'delta', name: 'Album Delta', preview_only: true };
    const { context } = loadHelper({ onFetchAlbumDetails: () => new Promise(() => {}) });
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'offline-notice.js'), 'utf8'), context);
    context.navigator = { onLine };
    context.noteServerUnreachable();
    const elements = context.getTrackModalElements();

    context.openTrackModal(album);

    assert.match(elements.list.innerHTML, /data-offline-notice/);
    assert.match(elements.list.innerHTML, new RegExp(`<p class="offline-notice__title"><span class="offline-notice__cloud">.*</span>${title}</p>`));
    assert.match(elements.list.innerHTML, detail);
  });
}

test('closing Album Details forgets the chosen duplicate copies, so the next open follows its card', () => {
  const { context } = loadHelper();
  context.state.modalDuplicateSourceIndices = { 'band-card': 1 };
  context.closeTrackModal();
  assert.deepEqual({ ...context.state.modalDuplicateSourceIndices }, {});
});

test('IAR-W15: a failed load is never reused: reopening an album after recovery asks the server again', async () => {
  let online = false;
  const album = { key: 'beta', name: 'Album Beta', preview_only: true };
  const { context } = loadHelper({
    onFetchAlbumDetails: () => {
      if (!online) throw new TypeError('Failed to fetch');
      return { ok: true, status: 200, json: async () => ({ ok: true, album: { ...album, preview_only: false, tracks: [{ title: 'One', path: 'b.mp3' }] } }) };
    },
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'offline-notice.js'), 'utf8'), context);
  context.openTrackModal(album);
  await flushMicrotasks();
  context.closeTrackModal();
  online = true;
  const before = context.fetchCalls.length;

  context.openTrackModal(album);
  await flushMicrotasks();

  assert.equal(context.fetchCalls.length, before + 1);
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['beta']);
});

test('IAR-W15: details answered from the device copy are shown, never kept as loaded, and loaded from the server on recovery', async () => {
  let fromCopy = true;
  const album = { key: 'gamma', name: 'Album Gamma', preview_only: true };
  const { context } = loadHelper({
    onFetchAlbumDetails: () => ({
      ok: true, status: 200,
      // From the copy with the worker's verdict that the server is unavailable.
      headers: { get: name => (fromCopy ? { 'X-Album-Haven-App-Copy': 'cache', 'X-Album-Haven-Server': 'unavailable' }[name] ?? null : null) },
      json: async () => ({ ok: true, album: { ...album, preview_only: false, tracks: [{ title: 'One', path: 'g.mp3' }] } }),
    }),
  });
  context.openTrackModal(album);
  await flushMicrotasks();
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['gamma'], 'the kept details are shown');
  assert.equal(context.isServerUnreachable(), true);
  const afterCopy = context.fetchCalls.length;

  fromCopy = false;
  context.noteServerReachable();
  await flushMicrotasks();

  assert.equal(context.fetchCalls.length, afterCopy + 1, 'the open details are asked of the server again');
  assert.equal(context.getCachedHydratedTrackModalAlbum('gamma')?.fromDeviceCopy, undefined, 'only the server answer is kept');
});

test('opening Album Details marks each phase, and a new open replaces the previous open\'s marks', () => {
  const { context } = loadHelper();
  const calls = [];
  context.performance = {
    mark: (name) => calls.push(`mark ${name}`),
    clearMarks: (name) => calls.push(`clear ${name}`),
  };

  context.markAlbumOpenPhase('shell');
  context.markAlbumOpenPhase('details-requested');
  context.markAlbumOpenPhase('details-loaded');
  context.markAlbumOpenPhase('rendered');

  assert.deepEqual(calls, [
    'clear album-haven:album-open:shell',
    'clear album-haven:album-open:details-requested',
    'clear album-haven:album-open:details-loaded',
    'clear album-haven:album-open:rendered',
    'mark album-haven:album-open:shell',
    'mark album-haven:album-open:details-requested',
    'mark album-haven:album-open:details-loaded',
    'mark album-haven:album-open:rendered',
  ]);
});

test('Album Details loading its details again keeps the album\'s saved covers in the artbox', () => {
  // Owner 2026-12-07: after a multi-cover save Album Details "returned to one art, reloaded, and then again showed
  // 2-cover artbox". Loading the details again shows the same stack the loaded details show.
  const covers = ['one', 'two', 'three'].map((id) => ({
    selection_id: id, image_url: `/cover?library_id=1&album_id=7&selection_id=${id}`,
  }));
  const { context } = loadHelper({ heldCover: 'blob:gallery-card-cover', onFetchAlbumDetails: () => new Promise(() => {}) });
  const { syncMobileAlbumComposition } = context;
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'album-details-components.js'), 'utf8'), context);
  context.syncMobileAlbumComposition = syncMobileAlbumComposition;
  context.ButtonComponent = { renderActionButton: () => '' };
  context.openTrackModal({
    key: 'holy war', name: 'Holy War', album_id: 7, preview_only: true, cover_ref: 'cover.jpg',
    selected_covers_loaded: true, selected_covers_revision: 1, selected_covers: covers,
  });
  const cover = context.getTrackModalElements().cover.innerHTML;
  assert.match(context.getTrackModalElements().list.innerHTML, /Loading album details/);
  assert.match(cover, /class="album-details-cover-stack" data-album-details-cover-count="3"/);
  assert.match(cover, /<img src="blob:gallery-card-cover" data-production-cover-src="\/cover\.png"/, 'the front stays the card preview already loaded');
  for (const id of ['two', 'three']) {
    assert.ok(cover.includes(`/cover?library_id=1&album_id=7&selection_id=${id}&size=480`), `${id} shows behind it`);
  }
});

// Owner 2026-12-11: "When I open the same album's album details in a row ... album details should not be loaded
// every time ... they can update info in the background, after cached page opened immediately."
const REOPEN_CARD = Object.freeze({
  key: 'alpha', album_id: 7, name: 'Album Alpha', album_artist: 'Chris Buck', year: '2001', preview_only: true, track_count: 2,
});

// The server's answer names the album by its reference; the gallery card by its key (as virtual-artist-grid.js does).
const productionAlbumRequestKey = (album) => String(album?.album_ref || album?.key || '').trim();

function reopenDetails(titles = ['One', 'Two']) {
  return {
    ...REOPEN_CARD,
    album_ref: 'ref:alpha',
    preview_only: false,
    tracks: titles.map((title, index) => ({ path: `alpha-${index + 1}.mp3`, title })),
    track_rows: titles.map((title, index) => ({ path: `alpha-${index + 1}.mp3`, display_title: title })),
  };
}

function detailsResponse(album, etag) {
  return {
    ok: true, status: 200, headers: { get: (name) => (name === 'ETag' ? etag : null) }, json: async () => ({ ok: true, album }),
  };
}

const notModifiedResponse = (etag) => ({
  ok: false, status: 304, headers: { get: (name) => (name === 'ETag' ? etag : null) },
  json: async () => { throw new SyntaxError('Unexpected end of JSON input'); },
});

// The page holds Album Alpha's details from an open, closed again; then the library changes elsewhere, which drops
// the loaded details (invalidateAllHydratedTrackModalAlbumDetails). `conditional` answers the check.
async function openedThenLibraryChanged({ conditional, card = REOPEN_CARD } = {}) {
  const loaded = loadHelper({
    initialAlbums: [card],
    onFetchAlbumDetails: ({ requestOptions }) => (requestOptions.headers?.['If-None-Match']
      ? conditional(requestOptions.headers['If-None-Match'])
      : detailsResponse(reopenDetails(), '"one"')),
  });
  const { context } = loaded;
  context.getAlbumRequestKey = productionAlbumRequestKey;
  context.openTrackModal(REOPEN_CARD);
  await flushMicrotasks();
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
  context.closeTrackModal();
  context.state.status.inventory_mutation_revision = 1;
  context.invalidateAllHydratedTrackModalAlbumDetails(1);
  assert.equal(context.getCachedHydratedTrackModalAlbum('alpha'), null, 'the loaded details are dropped as before');
  context.state.gallery.albumIndex.set('alpha', card);
  return { ...loaded, before: context.fetchCalls.length };
}

test('an album\'s details add the labels of its artist before the album is drawn', async () => {
  const labels = { split_artists: { 'Avelok (Poland)': 'Poland' } };
  const { context } = loadHelper({
    initialAlbums: [REOPEN_CARD],
    onFetchAlbumDetails: () => ({
      ok: true, status: 200, headers: { get: () => null },
      json: async () => ({ ok: true, album: reopenDetails(), artist_labels: labels }),
    }),
  });
  context.getAlbumRequestKey = productionAlbumRequestKey;
  const applied = [];
  context.applyArtistLabels = received => applied.push([received, context.renderTrackModalReleaseCalls.length]);
  context.openTrackModal(REOPEN_CARD);
  await flushMicrotasks();
  assert.deepEqual(applied, [[labels, 0]]);
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha']);
});

test('FTC-ALBUM-DETAILS-045: an album opened again after a library change shows at once from memory and asks once with its ETag', async () => {
  let answer = null;
  const { context, before } = await openedThenLibraryChanged({
    conditional: () => new Promise((resolve) => { answer = resolve; }),
  });

  context.openTrackModal(REOPEN_CARD);

  // Shown from memory in the same task, before the server answers: never a loading frame.
  assert.doesNotMatch(context.getTrackModalElements().list.innerHTML, /Loading album details/);
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha', 'alpha']);
  assert.deepEqual(context.renderTrackModalReleaseAlbums[1].tracks.map((track) => track.title), ['One', 'Two']);
  const sent = context.fetchCalls.slice(before);
  assert.deepEqual(sent.map((call) => [call.url, call.requestOptions.headers['If-None-Match'], call.requestOptions.cache]), [
    ['/album-details?album_key=alpha&album_id=7', '"one"', 'no-store'],
  ]);

  answer(notModifiedResponse('"one"'));
  await flushMicrotasks();
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha', 'alpha'], 'unchanged: the page stays as it was shown');
  assert.deepEqual(context.refreshOpenTrackModalVersionStateCalls, []);
  assert.deepEqual(context.showToastCalls, []);

  // Checked, the copy is loaded details again: the next open asks nothing.
  context.closeTrackModal();
  context.openTrackModal(REOPEN_CARD);
  await flushMicrotasks();
  assert.equal(context.fetchCalls.length, before + 1);
  assert.deepEqual(context.renderTrackModalReleaseCalls, ['alpha', 'alpha', 'alpha']);
});

// PR Gates 49006878732 (functional-5): the gallery applied another album's save only after the reopen. The open album
// then loaded its whole details again (304, then 200). An album shown from memory asks only whether it changed: the
// check already running under the applied revision answers, and a later library change asks again with the ETag.
test('FTC-ALBUM-DETAILS-045: a library change applied while a copy is shown asks only whether it changed', async () => {
  let answer = null;
  const { context, before } = await openedThenLibraryChanged({
    conditional: () => new Promise((resolve) => { answer = resolve; }),
  });
  context.openTrackModal(REOPEN_CARD);

  context.invalidateAllHydratedTrackModalAlbumDetails(1);
  const refresh = context.refreshOpenTrackModalAfterInventoryMutation();
  answer(notModifiedResponse('"one"'));
  assert.equal(await refresh, true);
  await flushMicrotasks();

  assert.deepEqual(context.fetchCalls.slice(before).map((call) => call.requestOptions.headers['If-None-Match']), ['"one"'],
    'one bodiless check, never the whole album again');
  assert.deepEqual(context.refreshOpenTrackModalVersionStateCalls, []);

  context.state.status.inventory_mutation_revision = 2;
  context.invalidateAllHydratedTrackModalAlbumDetails(2);
  const later = context.refreshOpenTrackModalAfterInventoryMutation();
  answer(notModifiedResponse('"one"'));
  assert.equal(await later, true);
  assert.deepEqual(context.fetchCalls.slice(before).map((call) => call.requestOptions.headers['If-None-Match']), ['"one"', '"one"'],
    'a newer library change asks again, still with the ETag');
  assert.deepEqual(context.refreshOpenTrackModalVersionStateCalls, []);
});

// Hosted run 48825551369: with no prewarm, a complete gallery card opens at once and the details answer arrives
// afterwards with its rows. That answer is kept as well (by the album's key and id, not by the object shown), so after
// a library change the reopen is served from memory and only asks whether it changed.
test('FTC-ALBUM-DETAILS-045: a first open with no preload keeps the answer, so the reopen only revalidates', async () => {
  const details = reopenDetails();
  const card = { ...REOPEN_CARD, preview_only: false, tracks: details.tracks.map(({ path }) => ({ path })) };
  const { context } = loadHelper({
    initialAlbums: [card],
    onFetchAlbumDetails: ({ requestOptions }) => (requestOptions.headers?.['If-None-Match']
      ? notModifiedResponse('"one"')
      : detailsResponse(details, '"one"')),
  });
  context.getAlbumRequestKey = productionAlbumRequestKey;
  context.openTrackModal(card);
  await flushMicrotasks();
  assert.deepEqual(context.fetchCalls.map((call) => call.requestOptions.headers['If-None-Match']), [undefined]);
  context.closeTrackModal();
  context.state.status.inventory_mutation_revision = 1;
  context.invalidateAllHydratedTrackModalAlbumDetails(1);

  context.openTrackModal(card);
  await flushMicrotasks();

  assert.doesNotMatch(context.getTrackModalElements().list.innerHTML, /Loading album details/);
  assert.deepEqual(context.fetchCalls.slice(1).map((call) => [call.url, call.requestOptions.headers['If-None-Match']]), [
    ['/album-details?album_key=alpha&album_id=7', '"one"'],
  ]);
  assert.deepEqual(context.findOpenedAlbumDetails('alpha', 7, { peek: true })?.track_rows.map((row) => row.display_title), ['One', 'Two']);
});

// FTC-ALBUM-DETAILS-045: after another album's save, the gallery card still carries the older library revision. Its
// reopen skips loaded details, as a stale card does, but shows the kept copy at once and asks for exactly its album id.
test('a card rendered before a library change reopens from memory and revalidates its exact album id', async () => {
  const { context, before } = await openedThenLibraryChanged({ conditional: () => notModifiedResponse('"one"') });
  const staleCard = new context.HTMLElement('stale-card');
  staleCard.setAttribute('data-album-key', 'alpha');
  staleCard.setAttribute('data-album', JSON.stringify({ ...REOPEN_CARD, track_count_preview: 2, identity_revision: 0 }));

  context.openTrackModalForButton(staleCard);

  assert.doesNotMatch(context.getTrackModalElements().list.innerHTML, /Loading album details/);
  assert.deepEqual(context.renderTrackModalReleaseAlbums.at(-1).tracks.map((track) => track.title), ['One', 'Two']);
  await flushMicrotasks();
  assert.deepEqual(context.fetchCalls.slice(before).map((call) => [call.url, call.requestOptions.headers['If-None-Match']]), [
    ['/album-details?album_key=alpha&album_id=7', '"one"'],
  ]);
});

test('an album that changed while closed opens from memory, then takes the new details in place', async () => {
  const changed = reopenDetails(['One (Remastered)', 'Two']);
  const { context, before } = await openedThenLibraryChanged({ conditional: () => detailsResponse(changed, '"two"') });

  context.openTrackModal(REOPEN_CARD);
  await flushMicrotasks();

  assert.equal(context.fetchCalls.length, before + 1);
  assert.deepEqual(context.renderTrackModalReleaseAlbums.at(-1).tracks.map((track) => track.title), ['One', 'Two']);
  assert.equal(context.refreshOpenTrackModalVersionStateCalls.length, 1);
  const [{ albumKey, album }] = context.refreshOpenTrackModalVersionStateCalls;
  assert.equal(albumKey, 'alpha');
  assert.deepEqual(album.tracks.map((track) => track.title), ['One (Remastered)', 'Two']);
  assert.equal(context.getCachedHydratedTrackModalAlbum('alpha'), album, 'the new details are loaded details');
});

test('an album the server no longer has under its key follows the server, never the copy shown', async () => {
  const { context, before } = await openedThenLibraryChanged({
    conditional: () => ({ ok: false, status: 404, headers: { get: () => null }, json: async () => ({ ok: false, error: 'Album not found' }) }),
  });
  let followed = 0;
  context.refreshOpenTrackModalAfterInventoryMutation = async () => { followed += 1; return true; };

  context.openTrackModal(REOPEN_CARD);
  await flushMicrotasks();

  assert.equal(context.fetchCalls.length, before + 1);
  assert.equal(followed, 1, 'the open album follows the lineage like any library change');
  context.closeTrackModal();
  context.openTrackModal(REOPEN_CARD);
  assert.match(context.getTrackModalElements().list.innerHTML, /Loading album details/, 'the copy is gone');
});

test('a card that already names other tracks (a split or a merge) loads the album, never the copy', async () => {
  const { context, before } = await openedThenLibraryChanged({
    conditional: () => { throw new Error('a split album is never checked from its copy'); },
    card: { ...REOPEN_CARD, track_count: 1 },
  });

  context.openTrackModal({ ...REOPEN_CARD, track_count: 1 });

  assert.match(context.getTrackModalElements().list.innerHTML, /Loading album details/);
  await flushMicrotasks();
  const sent = context.fetchCalls.slice(before);
  assert.deepEqual(sent.map((call) => call.requestOptions.headers['If-None-Match']), [undefined]);
});

test('a save of the album drops the copy at once, so the reopen loads the saved details', async () => {
  for (const save of [
    (context, album) => context.invalidateHydratedTrackModalAlbumDetails([album]),
    // An edit shown before it is saved replaces the loaded details: the copy goes too.
    (context, album) => context.cacheHydratedTrackModalAlbum('alpha', { ...album, name: 'Album Alpha (edited)' }),
  ]) {
    const loaded = loadHelper({
      initialAlbums: [REOPEN_CARD],
      onFetchAlbumDetails: () => detailsResponse(reopenDetails(), '"one"'),
    });
    const { context } = loaded;
    context.getAlbumRequestKey = productionAlbumRequestKey;
    context.openTrackModal(REOPEN_CARD);
    await flushMicrotasks();
    context.closeTrackModal();
    save(context, context.renderTrackModalReleaseAlbums[0]);
    context.state.status.inventory_mutation_revision = 1;
    context.invalidateAllHydratedTrackModalAlbumDetails(1);
    context.state.gallery.albumIndex.set('alpha', REOPEN_CARD);
    const before = context.fetchCalls.length;

    context.openTrackModal(REOPEN_CARD);

    assert.match(context.getTrackModalElements().list.innerHTML, /Loading album details/);
    await flushMicrotasks();
    assert.deepEqual(context.fetchCalls.slice(before).map((call) => call.requestOptions.headers['If-None-Match']), [undefined]);
  }
});

test('details answered from the device copy are never kept to open from memory', async () => {
  const { context } = loadHelper({
    initialAlbums: [REOPEN_CARD],
    onFetchAlbumDetails: () => ({
      ok: true, status: 200,
      headers: { get: (name) => ({ 'X-Album-Haven-App-Copy': 'cache', ETag: '"kept"' }[name] ?? null) },
      json: async () => ({ ok: true, album: reopenDetails() }),
    }),
  });
  context.openTrackModal(REOPEN_CARD);
  await flushMicrotasks();
  assert.equal(context.findOpenedAlbumDetails('alpha', 7), null);
});

test('hovering a card kept from an open loads nothing ahead: the open checks it then', async () => {
  const { context, before } = await openedThenLibraryChanged({ conditional: () => notModifiedResponse('"one"') });
  context.queueTrackModalAlbumDetailsPrewarm('alpha');
  await flushMicrotasks();
  assert.equal(context.fetchCalls.length, before);
});

// Request-capture contract (tests/ci/bounded-interactions.json, fetchTrackModalAlbumDetails): opening an album
// again from memory after a library change sends one conditional request and never the whole details again.
test('request capture: an album opened again from memory after a library change asks once, conditionally', async () => {
  const id = 'js:runtime/track-modal-lightbox-helpers.js#fetchTrackModalAlbumDetails';
  await measureInteractionContract(id, {
    setup: async (opens) => {
      const { context } = await openedThenLibraryChanged({ conditional: (etag) => notModifiedResponse(etag) });
      return { context, opens };
    },
    async act({ context, opens }, pass) {
      context.state.status.inventory_mutation_revision += 1;
      context.invalidateAllHydratedTrackModalAlbumDetails(context.state.status.inventory_mutation_revision);
      const before = context.fetchCalls.length;
      for (let open = 0; open < opens; open += 1) {
        context.closeTrackModal();
        context.openTrackModal(REOPEN_CARD);
        await flushMicrotasks();
      }
      const sent = context.fetchCalls.slice(before);
      if (pass === 1) {
        assert.deepEqual(sent.map((call) => [call.url, call.requestOptions.headers['If-None-Match']]), [
          ['/album-details?album_key=alpha&album_id=7', '"one"'],
        ]);
      }
      return { requests: sent.map((call) => call.url) };
    },
  });
});
