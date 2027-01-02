const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'virtual-artist-grid.js');
const helperSource = fs.readFileSync(helperPath, 'utf8');

test('retained source and destination cards refresh action identity without replacing artwork', () => {
  for (const reuse of ['cached', 'mounted']) {
    for (const oldRevision of [0, undefined]) {
      const albumKey = oldRevision === undefined ? 'artist::destination' : 'artist::source';
      const { context } = createRuntimeContext();
      const grid = vm.runInContext('virtualGrid', context);
      const image = new context.HTMLImageElement();
      image.complete = true;
      image.naturalWidth = 480;
      const action = (revision) => ({
        attributes: { 'data-album': JSON.stringify({ key: albumKey, identity_revision: revision }),
          'data-album-key': albumKey, 'data-album-version-key': 'current-version' },
        getAttribute(name) { return this.attributes[name] ?? null; },
        setAttribute(name, value) { this.attributes[name] = value; },
        removeAttribute(name) { delete this.attributes[name]; },
      });
      const oldActions = [action(oldRevision), action(oldRevision)];
      const freshAction = action(1);
      const retained = {
        getAttribute(name) { return name === 'data-gallery-card-key' ? albumKey : 'same-visual'; },
        querySelector(selector) { return selector.includes('img') ? image : oldActions[0]; },
        querySelectorAll() { return oldActions; },
      };
      let replacement;
      const fresh = {
        getAttribute: retained.getAttribute,
        querySelector() { return freshAction; },
        replaceWith(node) { replacement = node; },
      };
      const nextRoot = { querySelectorAll() { return [fresh]; } };
      if (reuse === 'cached') {
        grid.albumCardNodeCache.set(albumKey, retained);
        grid.reuseRenderedAlbumCards(nextRoot);
      } else {
        grid.reuseMatchingMountedAlbumCards({ querySelectorAll() { return [retained]; } }, nextRoot);
      }
      assert.equal(replacement, retained);
      assert.equal(retained.querySelector('img'), image);
      assert.deepEqual(oldActions.map(node => JSON.parse(node.getAttribute('data-album')).identity_revision), [1, 1]);
    }
  }
});
// Owner 2026-12-07: a reused card node shows the open-surface frame the fresh render gave its album.
test('a retained album card takes its open-surface frame from the fresh render', () => {
  const { context } = createRuntimeContext();
  const node = (framed) => {
    const attributes = new Set(framed ? ['data-album-surface-open'] : []);
    return {
      hasAttribute: (name) => attributes.has(name),
      toggleAttribute: (name, force) => (force ? attributes.add(name) : attributes.delete(name)),
      querySelector: () => null,
    };
  };
  const stale = node(true);
  context.refreshRetainedAlbumCardActions(stale, node(false));
  assert.equal(stale.hasAttribute('data-album-surface-open'), false);
  const reused = node(false);
  context.refreshRetainedAlbumCardActions(reused, node(true));
  assert.equal(reused.hasAttribute('data-album-surface-open'), true);
});

// A detached image whose decode the test settles.
function decodingImageClass(decodes) {
  return class {
    constructor() { this.attributes = {}; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) { return this.attributes[name] ?? null; }
    decode() { return new Promise((resolve, reject) => decodes.push({ src: this.src, resolve, reject })); }
  };
}

// Owner 2026-12-11 (Sandbox1, after cd71a2a0d): "I still saw art blinking in the gallery after a change of cover".
// A gallery refresh after the save redraws the card (its render key changed); the fresh image was empty and faded in.
test('a redrawn gallery card keeps its decoded picture, and takes a new one only once it has decoded', async () => {
  const { context } = createRuntimeContext();
  const decodes = [];
  context.Image = decodingImageClass(decodes);
  const image = (production) => {
    const node = new context.HTMLImageElement();
    node.attributes['data-production-cover-src'] = production;
    node.replacedBy = null;
    node.replaceWith = (other) => { node.replacedBy = other; };
    return node;
  };
  const cardWith = (img) => ({ querySelector: (selector) => (selector.includes('img') ? img : null) });
  const activated = [];

  // The redraw names the picture the card already shows: it stays, nothing is fetched.
  const shown = image('/cover?ref=saved.jpg&size=480');
  shown.complete = true;
  shown.naturalWidth = 480;
  const fresh = image('/cover?ref=saved.jpg&size=480');
  context.carryDecodedAlbumCardCover(cardWith(shown), cardWith(fresh), (root) => activated.push(root));
  assert.equal(fresh.replacedBy, shown, 'the shown picture takes the fresh, empty image\'s place');
  assert.equal(shown.replacedBy, null);
  assert.deepEqual(decodes, []);

  // A new picture: the shown one stays until the new one has decoded, then the decoded image takes its place.
  const freshNew = image('/cover?ref=new.jpg&size=480');
  freshNew.attributes['data-cover-ref'] = 'new.jpg';
  shown.isConnected = true;
  context.carryDecodedAlbumCardCover(cardWith(shown), cardWith(freshNew), (root) => activated.push(root));
  assert.equal(freshNew.replacedBy, shown);
  assert.equal(shown.replacedBy, null, 'the old pixels stay while the new picture decodes');
  assert.deepEqual(decodes.map((entry) => entry.src), ['/cover?ref=new.jpg&size=480']);
  decodes[0].resolve();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(shown.replacedBy.src, '/cover?ref=new.jpg&size=480');
  assert.equal(shown.replacedBy.getAttribute('data-cover-ref'), 'new.jpg');
  assert.deepEqual(activated, []);

  // The gallery's own redraw of a mounted card goes through it.
  const grid = vm.runInContext('virtualGrid', context);
  const mountedShown = image('/cover?ref=saved.jpg&size=480');
  mountedShown.complete = true;
  mountedShown.naturalWidth = 480;
  const mountedFresh = image('/cover?ref=saved.jpg&size=480');
  const mountedCard = (img, renderKey) => ({
    ...cardWith(img),
    childNodes: [],
    getAttribute: (name) => (name === 'data-gallery-card-key' ? 'artist::release' : renderKey),
    replaceChildren() {},
    replaceWith() {},
  });
  const existing = mountedCard(mountedShown, 'before-refresh');
  const next = mountedCard(mountedFresh, 'after-refresh');
  grid.reuseMatchingMountedAlbumCards({ querySelectorAll: () => [existing] }, { querySelectorAll: () => [next] });
  assert.equal(mountedFresh.replacedBy, mountedShown, 'a gallery refresh keeps the card\'s decoded picture');

  // A card that showed nothing decoded keeps the fresh image and its loader.
  const pending = image('/cover?ref=old.jpg&size=480');
  const freshOther = image('/cover?ref=new.jpg&size=480');
  context.carryDecodedAlbumCardCover(cardWith(pending), cardWith(freshOther), () => {});
  assert.equal(freshOther.replacedBy, null);
});

// Owner 2026-12-11: "When I selected a new cover, I saw that it got selected in the gallery in the background - and
// then it reloaded extra time." The card changes once, to the chosen picture; the confirmed save keeps it.
test('a cover save confirmed behind the gallery card keeps the card\'s decoded picture and names the saved cover', async () => {
  const { context } = createRuntimeContext();
  const album = { key: 'artist::release', name: 'Release', album_artist: 'Artist', cover_ref: 'covers/cover.jpg' };
  const shown = new context.HTMLImageElement();
  shown.complete = true;
  shown.naturalWidth = 480;
  shown.attributes['data-production-cover-src'] = '/cover-lookup/card/chosen.jpg?size=480';
  shown.src = '/cover/old';
  shown.hasAttribute = (name) => name in shown.attributes;
  const replacements = [];
  shown.replaceWith = (node) => replacements.push(node);
  const decodes = [];
  context.Image = decodingImageClass(decodes);
  let coverHtml = 0;
  const trigger = new context.HTMLElement();
  trigger.getAttribute = () => 'artist::release';
  const cover = {
    querySelector: () => shown,
    set innerHTML(_value) { coverHtml += 1; },
  };
  const attributes = {};
  const card = {
    querySelector: (selector) => (selector.startsWith('[data-open-tracklist') ? trigger : cover),
    querySelectorAll: () => [],
    setAttribute: (name, value) => { attributes[name] = value; },
  };
  context.document.querySelectorAll = (selector) => (selector === '.album-card' ? [card] : []);
  context.state.gallery = { albumIndex: new Map() };
  context.albumHasDisplayCover = () => true;
  context.buildAlbumDisplayCoverUrl = (item) => `/cover?ref=${item.cover_ref}&size=480`;

  context.refreshRenderedAlbumCoverOnly(album, { savedPictureShown: true });

  assert.equal(coverHtml, 0, 'the card is not drawn again');
  assert.equal(cover.querySelector(), shown);
  assert.equal(shown.getAttribute('data-production-cover-src'), '/cover?ref=covers/cover.jpg&size=480');
  assert.equal(attributes['data-gallery-card-render-key'], context.getAlbumCardRenderKey(album),
    'a later gallery render reuses the card');

  // The same address again (the save's answer while the chosen picture still shows) keeps it too.
  context.refreshRenderedAlbumCoverOnly(album);
  assert.equal(coverHtml, 0);
  // A new picture replaces the decoded one only once it has decoded: never an empty card.
  context.refreshRenderedAlbumCoverOnly({ ...album, cover_ref: 'covers/other.jpg' });
  assert.equal(coverHtml, 0);
  assert.equal(shown.src, '/cover/old');
  assert.deepEqual(decodes.map((entry) => entry.src), ['/cover?ref=covers/other.jpg&size=480']);
  decodes[0].resolve();
  await new Promise((resolve) => setImmediate(resolve));
  // The decoded picture itself takes the card image's place: no second fetch of a saved cover.
  assert.equal(shown.src, '/cover/old');
  assert.equal(replacements.length, 1);
  assert.equal(replacements[0].src, '/cover?ref=covers/other.jpg&size=480');
  assert.equal(replacements[0].getAttribute('data-production-cover-src'), '/cover?ref=covers/other.jpg&size=480');
  assert.equal(replacements[0].getAttribute('data-cover-visual-state'), 'ready');
  // One that cannot decode goes through the card's own loader.
  shown.isConnected = true;
  context.refreshRenderedAlbumCoverOnly({ ...album, cover_ref: 'covers/broken.jpg' });
  decodes[1].reject(new Error('decode failed'));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(coverHtml, 1);
});

const alertComponentPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'alert-components.js');
const alertComponentSource = fs.readFileSync(alertComponentPath, 'utf8');
const albumArtboxPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'album-artbox.js');
const albumArtboxSource = fs.readFileSync(albumArtboxPath, 'utf8');
const galleryMainComponentsPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-main-components.js');
const galleryMainComponentsSource = fs.readFileSync(galleryMainComponentsPath, 'utf8')
  + '\n' + fs.readFileSync(path.join(path.dirname(galleryMainComponentsPath), 'ratings-and-love.js'), 'utf8');
const galleryCardPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-card-component.js');
const galleryCardSource = fs.readFileSync(galleryCardPath, 'utf8');
const galleryAlbumTypesPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-album-types.js');
const galleryMainStatePath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-main-state.js');
const galleryMainStateSource = fs.readFileSync(galleryMainStatePath, 'utf8');
const galleryMainInteractionsPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-main-interactions.js');
const galleryMainInteractionsSource = fs.readFileSync(galleryMainInteractionsPath, 'utf8');
const schedulerPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'gallery-cover-load-scheduler.js');
const schedulerSource = fs.readFileSync(schedulerPath, 'utf8');
const galleryCssPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css');
const galleryCssSource = fs.readFileSync(galleryCssPath, 'utf8');

function createRuntimeContext() {
  class FakeElement {}
  class FakeImageElement extends FakeElement {
    constructor() {
      super();
      this.isConnected = true;
      this.loading = 'eager';
      this.attributes = {
        src: '/cover/old',
        srcset: '/cover?path=old 1x',
        loading: 'eager',
        fetchpriority: 'high',
      };
    }

    removeAttribute(name) {
      delete this.attributes[name];
    }

    setAttribute(name, value) {
      this.attributes[name] = String(value);
    }

    getAttribute(name) {
      return this.attributes[name] || '';
    }
  }

  class FakeDeferredCoverPlaceholder extends FakeElement {
    constructor(index) {
      super();
      this.attributes = {
        'data-deferred-cover-src': `/covers/deferred-${index}`,
        'data-deferred-cover-alt': `Deferred cover ${index}`,
        'data-cover-ref': `covers/deferred-${index}.jpg`,
        'data-remote-cover-url': '',
      };
      this.replacement = null;
    }

    getAttribute(name) {
      return this.attributes[name] || '';
    }

    replaceWith(element) {
      this.replacement = element;
    }
  }

  class FakeAlbumTitleButton extends FakeElement {
    constructor(albumKey, rect, sectionOccurrenceKey = '', albumName = '', albumYear = '') {
      super();
      this.albumKey = albumKey;
      this.rect = rect;
      this.sectionOccurrenceKey = sectionOccurrenceKey;
      this.albumName = albumName;
      this.albumYear = albumYear;
    }

    getAttribute(name) {
      if (name === 'data-album-key') return this.albumKey;
      if (name === 'data-album') return JSON.stringify({ name: this.albumName, year: this.albumYear });
      return '';
    }

    getBoundingClientRect() {
      return this.rect;
    }

    closest(selector) {
      if (selector !== '[data-virtual-section-key]' || !this.sectionOccurrenceKey) return null;
      return {
        dataset: { virtualSectionKey: this.sectionOccurrenceKey },
        getAttribute(name) {
          return name === 'data-virtual-section-key' ? this.dataset.virtualSectionKey : '';
        },
      };
    }
  }

  class FakeRenderedNode {
    constructor(tagName, html = '', attributes = {}) {
      this.tagName = tagName;
      this.innerHTML = html;
      this.parentNode = null;
      this.__images = [];
      this.__attributes = new Map(Object.entries(attributes));
      this.childNodes = [{ serializedHtml: html }];
      this.dataset = {};
      Object.defineProperty(this.dataset, 'virtualSectionKey', {
        configurable: true,
        get: () => this.__attributes.get('data-virtual-section-key') || '',
        set: (value) => {
          this.__attributes.set('data-virtual-section-key', String(value || ''));
        },
      });
      const virtualSectionKey = this.__attributes.get('data-virtual-section-key');
      if (virtualSectionKey) this.dataset.virtualSectionKey = virtualSectionKey;
    }

    get attributes() {
      return Array.from(this.__attributes, ([name, value]) => ({ name, value }));
    }

    remove() {
      if (this.parentNode && typeof this.parentNode.removeChild === 'function') {
        this.parentNode.removeChild(this);
      }
    }

    getAttribute(name) {
      if (name === 'data-virtual-section-key') return this.dataset.virtualSectionKey || '';
      return this.__attributes.get(name) || '';
    }

    setAttribute(name, value) {
      const normalizedValue = String(value || '');
      this.__attributes.set(name, normalizedValue);
    }

    removeAttribute(name) {
      this.__attributes.delete(name);
    }

    replaceChildren(...nodes) {
      this.childNodes = nodes;
      this.innerHTML = nodes.map((node) => String(node?.serializedHtml || '')).join('');
    }

    isEqualNode(other) {
      return Boolean(
        other
        && this.tagName === other.tagName
        && this.innerHTML === other.innerHTML
      );
    }

    querySelectorAll(selector) {
      if (selector === '.cover img') return this.__images;
      return [];
    }
  }

  class FakeScratchElement {
    constructor() {
      this._innerHTML = '';
      this.firstElementChild = null;
    }

    set innerHTML(value) {
      this._innerHTML = String(value || '');
      const normalized = this._innerHTML.trim();
      if (!normalized) {
        this.firstElementChild = null;
        return;
      }
      const outerMatch = normalized.match(/^<([a-z0-9-]+)([^>]*)>([\s\S]*)<\/\1>$/i);
      const tagName = outerMatch?.[1]?.toLowerCase() || 'div';
      const attributeText = outerMatch?.[2] || '';
      const innerHtml = outerMatch?.[3] || '';
      const attributes = {};
      Array.from(attributeText.matchAll(/([a-z0-9-]+)="([^"]*)"/gi)).forEach((match) => {
        attributes[match[1]] = match[2];
      });
      this.firstElementChild = new FakeRenderedNode(tagName, innerHtml, attributes);
    }

    get innerHTML() {
      return this._innerHTML;
    }
  }

  const scrollListeners = new Map();
  const scrollEl = {
    clientWidth: 980,
    clientHeight: 640,
    scrollTop: 0,
    scrollLeft: 0,
    getBoundingClientRect() {
      return { top: 0, right: 980, bottom: 640, left: 0, width: 980, height: 640 };
    },
    addEventListener(type, listener) {
      const listeners = scrollListeners.get(type) || [];
      listeners.push(listener);
      scrollListeners.set(type, listeners);
    },
    removeEventListener(type, listener) {
      const listeners = scrollListeners.get(type) || [];
      scrollListeners.set(type, listeners.filter((candidate) => candidate !== listener));
    },
    dispatchEvent(event) {
      const listeners = scrollListeners.get(event?.type) || [];
      listeners.forEach((listener) => listener.call(this, event));
      return true;
    },
  };
  const containerEl = {
    innerHTML: '',
    children: [],
    style: {},
    syncInnerHtml() {
      this.innerHTML = this.children.map((child) => child.innerHTML || '').join('');
    },
    querySelectorAll(selector) {
      if (selector === '[data-deferred-cover-src]') {
        return context.__deferredCoverPlaceholders.filter((placeholder) => !placeholder.replacement);
      }
      if (
        selector === '.album-title-button[data-open-tracklist="1"][data-album-key]'
        || selector === '[data-open-tracklist="1"][data-album-key]'
      ) {
        return context.__albumTitleButtons;
      }
      if (selector === '.cover img') {
        return Array.isArray(context.__rows) ? context.__rows : [];
      }
      if (selector === '.album-row[data-section-key][data-block-index]') {
        context.__rowSelectorQueryCount += 1;
        return context.__rowSelectorQueryCount % 2 === 0 && Array.isArray(context.__rows)
          ? context.__rows
          : [];
      }
      return [];
    },
    querySelector(selector) {
      if (selector === '[data-deferred-cover-src]') {
        return context.__deferredCoverPlaceholders.find((placeholder) => !placeholder.replacement) || null;
      }
      if (selector === '.cover img[data-gallery-cover-priority="visible"][data-cover-visual-state="ready"]') {
        return context.__firstReadyCover || null;
      }
      return null;
    },
    appendChild(child) {
      const existingIndex = this.children.indexOf(child);
      if (existingIndex >= 0) {
        this.children.splice(existingIndex, 1);
      }
      child.parentNode = this;
      this.children.push(child);
      this.syncInnerHtml();
      return child;
    },
    removeChild(child) {
      const index = this.children.indexOf(child);
      if (index >= 0) {
        this.children.splice(index, 1);
        child.parentNode = null;
      }
      this.syncInnerHtml();
      return child;
    },
  };
  Object.setPrototypeOf(containerEl, FakeElement.prototype);
  const topSpacerEl = { style: { height: '' } };
  const bottomSpacerEl = { style: { height: '' } };
  const elementsById = {
    'albums-scroll': scrollEl,
    'artist-groups': containerEl,
    'albums-spacer-top': topSpacerEl,
    'albums-spacer-bottom': bottomSpacerEl,
  };

  const documentListeners = new Map();
  const context = {
    // The page loads the shared Button component before the runtime bundle.
    ButtonComponent: require('../../../music_app/static/js/button-component.js'),
    Map,
    Math,
    HTMLElement: FakeElement,
    HTMLImageElement: FakeImageElement,
    state: {
      view: {
        artist_groups: [],
        primary_artist_groups: [],
        family_artist_groups: [],
      },
      gallery: {
        albumIndex: new Map(),
      },
    },
    document: {
      body: {
        classList: {
          contains(className) {
            return className === 'modal-open' && context.__modalOpen;
          },
        },
      },
      getElementById(id) {
        return elementsById[id] || null;
      },
      createElement(tagName) {
        if (String(tagName || '').toLowerCase() === 'img') return new FakeImageElement();
        return new FakeScratchElement();
      },
      querySelectorAll() {
        return [];
      },
      addEventListener(type, listener) {
        const listeners = documentListeners.get(type) || [];
        listeners.push(listener);
        documentListeners.set(type, listeners);
      },
      removeEventListener(type, listener) {
        const listeners = documentListeners.get(type) || [];
        documentListeners.set(type, listeners.filter((candidate) => candidate !== listener));
      },
      dispatchEvent(event) {
        const listeners = documentListeners.get(event?.type) || [];
        listeners.forEach((listener) => listener.call(this, event));
        return true;
      },
    },
    window: {
      addEventListener() {},
      removeEventListener() {},
    },
    __nextTimeoutId: 0,
    __scheduledBrowserTimeouts: [],
    __deferredCoverPlaceholders: [],
    __albumTitleButtons: [],
    __firstReadyCover: null,
    __rowSelectorQueryCount: 0,
    __modalOpen: false,
    __documentListeners: documentListeners,
    clearedBrowserTimeouts: [],
    canceledBrowserAnimationFrames: [],
    scheduleBrowserAnimationFrame(callback) {
      return callback ? 1 : 0;
    },
    cancelBrowserAnimationFrame(frameId) {
      context.canceledBrowserAnimationFrames.push(frameId);
    },
    scheduleBrowserTimeout(callback, delay) {
      context.__nextTimeoutId += 1;
      context.__scheduledBrowserTimeouts.push({
        id: context.__nextTimeoutId,
        callback,
        delay,
      });
      return context.__nextTimeoutId;
    },
    clearBrowserTimeout(timeoutId) {
      context.clearedBrowserTimeouts.push(timeoutId);
    },
    escapeHtml(value) {
      return String(value ?? '');
    },
    renderStars(rating) {
      const filledCount = Number.isInteger(rating) && rating >= 1 && rating <= 10
        ? rating
        : 0;
      return Array.from({ length: 10 }, (_value, index) => (
        `<span class="star${index < filledCount ? ' filled' : ''}">`
        + `${index < filledCount ? '&#9733;' : '&#9734;'}</span>`
      )).join('');
    },
    formatAlbumDuration(seconds) {
      return `${Number(seconds || 0)}s`;
    },
    buildAlbumDisplayCoverUrl(album) {
      return `/covers/${encodeURIComponent(String(album?.name || ''))}`;
    },
    albumHasDisplayCover(album) {
      return Boolean(album?.hasCover);
    },
    buildDisplayGroups(groups) {
      return Array.isArray(groups) ? groups : [];
    },
    getAlbumPathSignature(album) {
      return String(album?.pathSignature || '');
    },
    groupAlbumTracks(tracks) {
      return {
        groups: [
          { tracks: tracks.slice(0, 2) },
          { isBonus: true, tracks: tracks.slice(2) },
        ],
      };
    },
    queuedTrackModalAlbumDetailPrewarms: [],
    queuedVisibleTrackModalAlbumDetailPrewarms: 0,
    visibleTrackModalAlbumDetailPrewarmCalls: [],
    galleryCoverSchedulerEnqueues: [],
    galleryCoverSchedulerGeneration: 0,
    galleryCoverFamilyPrefetchEnsures: 0,
    galleryCoverFamilyPrefetchReconciliations: [],
    galleryCoverSchedulerSuspends: [],
    galleryCoverSchedulerResumes: 0,
    galleryCoverSchedulerPromotions: [],
    galleryCoverLoadScheduler: {
      diagnostics: {
        active: 0,
        activeBackground: 0,
        queuedVisible: 0,
        queuedNear: 0,
      },
      startGeneration() {
        context.galleryCoverSchedulerGeneration += 1;
        return context.galleryCoverSchedulerGeneration;
      },
      ensureFamilyPrefetchReconciliation() {
        context.galleryCoverFamilyPrefetchEnsures += 1;
        return context.galleryCoverFamilyPrefetchEnsures;
      },
      reconcileFamilyPrefetch(productionUrls, options) {
        context.galleryCoverFamilyPrefetchReconciliations.push({
          productionUrls: [...productionUrls],
          ...options,
        });
        return Promise.resolve({ cancelled: false });
      },
      suspend(reason) {
        context.galleryCoverSchedulerSuspends.push(reason);
        return [];
      },
      resume() {
        context.galleryCoverSchedulerResumes += 1;
      },
      pruneObsoleteConsumerTasks() {},
      promote(productionUrl, priority) {
        context.galleryCoverSchedulerPromotions.push({ productionUrl, priority });
        return true;
      },
      isForegroundIdle() {
        const diagnostics = context.galleryCoverLoadScheduler.diagnostics;
        return Number(diagnostics.queuedVisible || 0) === 0
          && Number(diagnostics.queuedNear || 0) === 0
          && Number(diagnostics.active || 0) - Number(diagnostics.activeBackground || 0) === 0;
      },
      enqueue(productionUrl, options) {
        context.galleryCoverSchedulerEnqueues.push({ productionUrl, ...options });
        return Promise.resolve({ cached: true, productionUrl });
      },
    },
    queueTrackModalAlbumDetailsPrewarm(albumKey) {
      context.queuedTrackModalAlbumDetailPrewarms.push(albumKey);
    },
    queueVisibleTrackModalAlbumDetailsPrewarm(container, scroll, limit) {
      context.queuedVisibleTrackModalAlbumDetailPrewarms += 1;
      context.visibleTrackModalAlbumDetailPrewarmCalls.push({ container, scroll, limit });
    },
  };

  context.resolveViewAlbumTop ??= () => '';
  vm.createContext(context);
  vm.runInContext(alertComponentSource, context, { filename: alertComponentPath });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(alertComponentPath), 'offline-notice.js'), 'utf8'), context);
  require('../helpers/pending-projection-fetch').loadPendingProjectionFetch(context);
  vm.runInContext(albumArtboxSource, context, { filename: albumArtboxPath });
  vm.runInContext(galleryMainComponentsSource, context, { filename: galleryMainComponentsPath });
  vm.runInContext(galleryCardSource, context, { filename: galleryCardPath });
  vm.runInContext(fs.readFileSync(galleryAlbumTypesPath, 'utf8'), context, { filename: galleryAlbumTypesPath });
  vm.runInContext(galleryMainStateSource, context, { filename: galleryMainStatePath });
  vm.runInContext(galleryMainInteractionsSource, context, { filename: galleryMainInteractionsPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.createDeferredCoverPlaceholders = (count) => {
    context.__deferredCoverPlaceholders = Array.from(
      { length: count },
      (_value, index) => new FakeDeferredCoverPlaceholder(index),
    );
    return context.__deferredCoverPlaceholders;
  };
  context.createAlbumTitleButton = (
    albumKey,
    rect,
    sectionOccurrenceKey = '',
    albumName = '',
    albumYear = '',
  ) => (
    new FakeAlbumTitleButton(albumKey, rect, sectionOccurrenceKey, albumName, albumYear)
  );
  return { context, scrollEl, containerEl, topSpacerEl, bottomSpacerEl };
}

for (const scrollTop of [0, 840]) {
  test(`a hidden Scan Page gallery retains absolute scroll ${scrollTop} when layout returns`, () => {
    const { context, scrollEl } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    const visibleRect = scrollEl.getBoundingClientRect;
    scrollEl.scrollTop = scrollTop;
    scrollEl.getBoundingClientRect = () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 });
    context.__albumTitleButtons = [context.createAlbumTitleButton(
      'retained-album', { top: 0, bottom: 0 }, 'artist:all:Retained:0', 'Retained',
    )];

    const anchor = virtualGrid.captureScrollAnchor();
    scrollEl.getBoundingClientRect = visibleRect;
    context.__albumTitleButtons = [context.createAlbumTitleButton(
      'retained-album', { top: 43, bottom: 280 }, 'artist:all:Retained:0', 'Retained',
    )];
    virtualGrid.restoreScrollAnchor(anchor);

    assert.equal(scrollEl.scrollTop, scrollTop, 'Zero-size hidden geometry cannot become a visible card anchor');
  });
}

test('an anchor restored while a phone page hides the gallery books no visual phase', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const visibleRect = scrollEl.getBoundingClientRect;
  scrollEl.scrollTop = 700;
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'anchor-album', { top: -53, bottom: 37 }, 'artist:all:Anchor Artist:0', 'Anchor Album', '2001',
  )];
  const anchor = virtualGrid.captureScrollAnchor();
  assert.equal(anchor.offsetTop, -53);

  // display:none behind the album page: no box, scrollTop reads 0 and ignores writes.
  let hidden = true;
  Object.defineProperty(scrollEl, 'scrollTop', {
    configurable: true,
    get: () => (hidden ? 0 : 700),
    set: () => {},
  });
  scrollEl.getBoundingClientRect = () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 });
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'anchor-album', { top: 0, bottom: 0 }, 'artist:all:Anchor Artist:0', 'Anchor Album', '2001',
  )];
  virtualGrid.restoreScrollAnchor(anchor);

  assert.ok(!containerEl.style.translate, 'zero hidden offsets must not shift the gallery content');
  assert.equal(virtualGrid._scrollAnchorVisualPhase, 0);

  hidden = false;
  scrollEl.getBoundingClientRect = visibleRect;
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'anchor-album', { top: -53, bottom: 37 }, 'artist:all:Anchor Artist:0', 'Anchor Album', '2001',
  )];
  virtualGrid.restoreScrollAnchor(anchor);
  assert.ok(!containerEl.style.translate);
  assert.equal(scrollEl.scrollTop, 700);
});

test('visible cover priming promotes scheduler work discovered after transient layout', () => {
  const { context, scrollEl } = createRuntimeContext();
  Object.setPrototypeOf(scrollEl, context.HTMLElement.prototype);
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Neal Morse';
  const images = Array.from({ length: 5 }, (_value, index) => {
    const image = new context.HTMLImageElement();
    image.setAttribute('data-production-cover-src', `/cover/visible-after-layout-${index}`);
    image.setAttribute('data-gallery-cover-priority', 'near');
    image.setAttribute('fetchpriority', 'low');
    image.getBoundingClientRect = () => ({ top: 20, bottom: 260, width: 240, height: 240 });
    return image;
  });
  context.__rows = images;

  virtualGrid.primeVisibleCoverImages();

  assert.equal(images.every((image) => image.getAttribute('data-gallery-cover-priority') === 'visible'), true);
  assert.deepEqual(context.galleryCoverSchedulerPromotions, images.map((_image, index) => ({
    productionUrl: `/cover/visible-after-layout-${index}`,
    priority: 'visible',
  })));
  assert.equal(images.slice(0, 4).every((image) => image.getAttribute('fetchpriority') === 'high'), true);
  assert.equal(images[4].getAttribute('fetchpriority'), 'low');
});

function createMeasuredRow(sectionKey, blockIndex, options = {}) {
  let rowMeasureCalls = 0;
  let cardMeasureCalls = 0;
  const cardHeights = Array.isArray(options.cardHeights) ? options.cardHeights : [];
  return {
    getAttribute(name) {
      if (name === 'data-section-key') return sectionKey;
      if (name === 'data-block-index') return String(blockIndex);
      return '';
    },
    querySelectorAll(selector) {
      if (selector !== '.album-card') return [];
      return cardHeights.map((height) => ({
        getBoundingClientRect() {
          cardMeasureCalls += 1;
          return { height };
        },
      }));
    },
    getBoundingClientRect() {
      rowMeasureCalls += 1;
      return { height: options.rowHeight || 0 };
    },
    get rowMeasureCalls() {
      return rowMeasureCalls;
    },
    get cardMeasureCalls() {
      return cardMeasureCalls;
    },
  };
}

test('render adopts same-cover in-flight work before pruning removed cover consumers', async () => {
  const { context, containerEl } = createRuntimeContext();
  const releaseWaiters = [];
  let released = false;
  const requestTokens = new WeakMap();
  context.AbortController = AbortController;
  context.galleryCoverPreviewCache = {
    normalizeProductionUrl(value) { return String(value || '').trim(); },
    recordInFlightPreemption() {},
    async resolve(productionUrl) {
      if (!released) {
        await new Promise((resolve) => { releaseWaiters.push(resolve); });
      }
      return { cached: true, displayUrl: `blob:${productionUrl}`, productionUrl };
    },
    async prefetch(productionUrl) {
      return { cached: true, productionUrl };
    },
  };
  context.beginGalleryCoverImageRequest = (image, productionUrl) => {
    const requestToken = Symbol(productionUrl);
    requestTokens.set(image, requestToken);
    image.setAttribute('data-production-cover-src', productionUrl);
    return { image, productionUrl, requestToken };
  };
  context.commitGalleryCoverImageRequest = (request, result) => {
    if (requestTokens.get(request.image) !== request.requestToken) return false;
    request.image.setAttribute('src', result.displayUrl);
    return true;
  };
  context.restoreGalleryCoverImageRequest = (request) => {
    if (requestTokens.get(request.image) !== request.requestToken) return null;
    request.image.setAttribute('data-gallery-cover-src', request.productionUrl);
    request.image.removeAttribute('data-gallery-cover-loading');
    return request.image;
  };
  vm.runInContext(schedulerSource, context, { filename: schedulerPath });
  const scheduler = vm.runInContext('galleryCoverLoadScheduler', context);
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sameCoverUrl = '/cover/retained';
  const removedCoverUrl = '/cover/removed';
  const oldSameCoverImage = new context.HTMLImageElement();
  const oldRemovedCoverImage = new context.HTMLImageElement();
  const generationOne = scheduler.startGeneration();
  const sameCoverPromise = scheduler.enqueue(sameCoverUrl, {
    generation: generationOne,
    image: oldSameCoverImage,
    priority: 'visible',
  });
  const removedCoverPromise = scheduler.enqueue(removedCoverUrl, {
    generation: generationOne,
    image: oldRemovedCoverImage,
    priority: 'visible',
  });
  const sameCoverTask = scheduler.tasks.get(sameCoverUrl);
  const removedCoverTask = scheduler.tasks.get(removedCoverUrl);
  assert.equal(sameCoverTask.started, true);
  assert.equal(removedCoverTask.started, true);

  const generationTwo = scheduler.startGeneration();
  virtualGrid._coverLoadGeneration = generationTwo;
  const nextSameCoverImage = new context.HTMLImageElement();
  nextSameCoverImage.setAttribute('data-gallery-cover-src', sameCoverUrl);
  nextSameCoverImage.removeAttribute('data-gallery-cover-loading');
  const originalQuerySelectorAll = containerEl.querySelectorAll.bind(containerEl);
  containerEl.querySelectorAll = (selector) => (
    selector === 'img[data-gallery-cover-src]'
      && nextSameCoverImage.getAttribute('data-gallery-cover-src')
      ? [nextSameCoverImage]
      : originalQuerySelectorAll(selector)
  );
  virtualGrid.sections = [{
    blocksData: [],
    bottom: 100,
    kind: 'artist',
    sectionKey: 'retained-cover-section',
    top: 0,
  }];
  virtualGrid.totalHeight = 100;
  virtualGrid.renderSection = () => '<section></section>';
  virtualGrid.patchRenderedSections = () => {
    oldSameCoverImage.isConnected = false;
    oldRemovedCoverImage.isConnected = false;
  };
  virtualGrid.scheduleSelectedFamilyCoverPrefetch = () => {};
  virtualGrid.prewarmVisibleAlbumDetails = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};

  try {
    virtualGrid.render(true);

    assert.equal(
      sameCoverTask.cancelled,
      false,
      'the original same-cover task must remain in flight for the replacement consumer',
    );
    assert.equal(scheduler.tasks.get(sameCoverUrl), sameCoverTask);
    assert.equal(sameCoverTask.generation, generationTwo);
    assert.equal(
      sameCoverTask.imageRequests.some((request) => request.image === nextSameCoverImage),
      true,
      'the replacement image must adopt the existing same-cover task',
    );
    assert.equal(removedCoverTask.cancelled, true, 'a cover removed by the patch must be pruned');
    assert.equal(removedCoverTask.abortController.signal.aborted, true);
  } finally {
    released = true;
    releaseWaiters.splice(0).forEach((release) => release());
    await Promise.allSettled([sameCoverPromise, removedCoverPromise]);
  }
});

{
  const { context } = createRuntimeContext();
  const summary = JSON.parse(JSON.stringify(context.getAlbumCardSummary({
    preview_only: true,
    track_count_preview: 15,
    tracks: [
      { path: 'C:/Music/Studio Records/track-5.mp3' },
    ],
  })));
  assert.equal(
    summary.trackCount,
    15,
    'a compact preview must render its authoritative membership count instead of its partial hydrated tracks',
  );
}

// DUP-COUNT-01: an album whose tracks hold two copies shows the copy the server counted, not every track.
{
  const { context } = createRuntimeContext();
  const summary = JSON.parse(JSON.stringify(context.getAlbumCardSummary({
    preview_only: false,
    track_count_preview: 25,
    total_duration_display: '83m 20s',
    copy_track_count: 15,
    copy_total_duration_display: '50:00',
    tracks: Array.from({ length: 25 }, (_, index) => ({ path: `C:/Music/DDT/${index}.flac`, duration_seconds: 200 })),
  })));
  assert.deepEqual(summary, { trackCount: 15, lengthDisplay: '50:00' });
}

{
  const { context } = createRuntimeContext();
  const summary = JSON.parse(JSON.stringify(context.getAlbumCardSummary({
    total_duration_seconds: 480,
    total_duration_display: '8m',
    tracks: [
      { duration_seconds: 100 },
      { duration_seconds: 200 },
      { duration_seconds: 300 },
    ],
  })));
  assert.deepEqual(summary, {
    trackCount: 2,
    lengthDisplay: '300s',
  });
}

{
  const { context } = createRuntimeContext();
  assert.equal(context.resolveGalleryRendererMode('cards'), 'cards');
  assert.equal(context.resolveGalleryRendererMode('covers'), 'covers');
  assert.equal(context.resolveGalleryRendererMode('list'), 'list');
  assert.equal(context.resolveGalleryRendererMode('unexpected-mode'), 'cards');
  const cardsConfig = context.getGalleryModeConfig('cards');
  const coversConfig = context.getGalleryModeConfig('covers');
  const listConfig = context.getGalleryModeConfig('list');
  assert.equal(cardsConfig.mode, 'cards');
  assert.equal(cardsConfig.renderer, context.renderArtistGroupsCardMode);
  assert.equal(cardsConfig.layoutConfig, context.CARD_GALLERY_LAYOUT_CONFIG);
  assert.equal(coversConfig.mode, 'covers');
  assert.equal(coversConfig.renderer, context.renderArtistGroupsCardMode);
  assert.equal(coversConfig.layoutConfig, context.CARD_GALLERY_LAYOUT_CONFIG);
  assert.equal(listConfig.mode, 'list');
  assert.equal(listConfig.renderer, context.renderArtistGroupsCardMode);
  assert.equal(listConfig.layoutConfig, context.CARD_GALLERY_LAYOUT_CONFIG);
  assert.equal(context.getGalleryModeRenderer('covers'), context.renderArtistGroupsCardMode);
  assert.equal(context.getGalleryModeRenderer('list'), context.renderArtistGroupsCardMode);
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};

  virtualGrid.setGroups([], [], [], {
    preserveMountedGalleryChildren: true,
    preserveScroll: true,
  });
  assert.equal(
    virtualGrid._preserveExistingChildrenGeneration,
    virtualGrid._renderGeneration,
  );

  virtualGrid.setGroups([], [], [], { preserveScroll: true });
  assert.equal(virtualGrid._preserveExistingChildrenGeneration, -1);
}

{
  const { context, containerEl, topSpacerEl, bottomSpacerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.artist_groups = [
    {
      artist: 'Fallback Artist',
      artist_display: 'Fallback Artist',
      albums: [
        {
          key: 'fallback-1',
          name: 'Fallback Album',
          album_artist: 'Fallback Artist',
          album_rating: 7,
          tracks: [{ duration_seconds: 120 }],
          total_duration_seconds: 120,
        },
      ],
    },
  ];
  virtualGrid.setGroups([], [], null, {});
  assert.ok(containerEl.innerHTML.includes('Fallback Artist'));
  assert.ok(containerEl.innerHTML.includes('Fallback Album'));
  assert.equal(topSpacerEl.style.height, '0px');
  assert.equal(bottomSpacerEl.style.height, '0px');
  assert.equal(context.getIndexedAlbum('fallback-1')?.name, 'Fallback Album');
}

function createResponsiveGalleryScenario(galleryScalePercent, clientWidth, albumCount = 6) {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const albums = Array.from({ length: albumCount }, (_value, index) => ({
    key: `responsive-${index + 1}`,
    name: `Responsive Album ${index + 1}`,
    album_artist: 'Responsive Artist',
    tracks: [],
  }));
  const section = {
    kind: 'artist',
    sectionKey: 'all:Responsive Artist:0',
    sectionType: 'all',
    group: {
      artist: 'Responsive Artist',
      artist_display: 'Responsive Artist',
      albums,
    },
  };
  context.state.view.gallery_scale_percent = galleryScalePercent;
  scrollEl.clientWidth = clientWidth;
  virtualGrid.sections = [section];
  virtualGrid.recalculate();
  return {
    albums,
    context,
    scrollEl,
    section,
    virtualGrid,
  };
}

function extractFirstGridTemplate(markup) {
  return String(markup || '').match(/grid-template-columns:\s*([^;]+);/)?.[1]?.trim() || '';
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const albumKey = 'snow-white-and-the-seven-dwarfs';
  const sectionKeys = [
    'artist:all:Frank Churchill:8',
    'artist:all:Frank Churchill / Leigh Harline / Larry Morey:9',
    'artist:all:Frank Churchill / Leigh Harline / Larry Morey / Frank Churchill / Larry Morey:10',
    'artist:all:Larry Morey:11',
    'artist:all:Leigh Harline:12',
  ];
  const occurrenceRects = [
    { top: -1009, bottom: -571 },
    { top: -505, bottom: -67 },
    { top: 0, bottom: 438 },
    { top: 504, bottom: 942 },
    { top: 1008, bottom: 1446 },
  ];
  context.__albumTitleButtons = sectionKeys.map((sectionKey, index) => (
    context.createAlbumTitleButton(albumKey, occurrenceRects[index], sectionKey)
  ));
  scrollEl.scrollTop = 7601;

  const anchor = virtualGrid.captureScrollAnchor();
  assert.equal(anchor.albumKey, albumKey);
  assert.equal(
    anchor.sectionOccurrenceKey,
    sectionKeys[2],
    'capture must record the exact repeated artist-section occurrence at the viewport',
  );

  context.__albumTitleButtons = sectionKeys.map((sectionKey, index) => (
    context.createAlbumTitleButton(albumKey, occurrenceRects[index], sectionKey)
  ));
  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(
    scrollEl.scrollTop,
    7601,
    'restore must keep the captured repeated occurrence instead of jumping 1009px to the first album-key match',
  );
}

test('scroll anchoring selects the visible card when its title is above the viewport', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const visible = context.createAlbumTitleButton('visible-card', { top: -80, bottom: -60 },
    'artist:all:Visible Artist:0', 'Visible Album', '2026');
  const next = context.createAlbumTitleButton('next-card', { top: 220, bottom: 240 },
    'artist:all:Next Artist:0', 'Next Album', '2026');
  const originalClosest = visible.closest?.bind(visible);
  const card = { getBoundingClientRect: () => ({ top: -100, bottom: 200 }) };
  visible.closest = selector => selector === '.album-card' ? card : originalClosest?.(selector);
  context.__albumTitleButtons = [visible, next];
  scrollEl.scrollTop = 1000;
  const anchor = virtualGrid.captureScrollAnchor();
  assert.equal(anchor.albumKey, 'visible-card');
  assert.equal(anchor.offsetTop, -100);
});

test('scroll anchoring retains the card box when its title moves within the card', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const trigger = context.createAlbumTitleButton('same-album', { top: 52, bottom: 72 },
    'artist:all:Anchor Artist:0', 'Same Album', '2026');
  const originalClosest = trigger.closest?.bind(trigger);
  let cardTop = 12;
  const card = { getBoundingClientRect: () => ({ top: cardTop, bottom: cardTop + 100 }) };
  trigger.closest = selector => selector === '.album-card' ? card : originalClosest?.(selector);
  context.__albumTitleButtons = [trigger];
  scrollEl.scrollTop = 1000;
  const anchor = virtualGrid.captureScrollAnchor();
  assert.equal(anchor.anchorBox, 'card');
  assert.equal(anchor.offsetTop, 12);
  cardTop = 42;
  virtualGrid.restoreScrollAnchor(anchor);
  assert.equal(scrollEl.scrollTop, 1030, 'restoration follows the card, not the unchanged title coordinate');
});

test('scroll anchoring restores exact card geometry after interaction transforms are removed', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const trigger = context.createAlbumTitleButton(
    'same-album',
    { top: 52, bottom: 72 },
    'artist:all:Anchor Artist:0',
    'Same Album',
    '2026',
  );
  const originalClosest = trigger.closest?.bind(trigger);
  let cardTop = 11;
  const card = {
    getBoundingClientRect: () => ({ top: cardTop, bottom: cardTop + 200 }),
  };
  const row = {
    getBoundingClientRect: () => ({ top: 12, bottom: 212 }),
  };
  trigger.closest = selector => {
    if (selector === '.album-card') return card;
    if (selector === '.album-row') return row;
    return originalClosest?.(selector);
  };
  context.__albumTitleButtons = [trigger];
  scrollEl.scrollTop = 1000;

  const anchor = virtualGrid.captureScrollAnchor();
  assert.equal(anchor.anchorBox, 'card');
  assert.equal(anchor.offsetTop, 11);

  cardTop = 10;
  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(
    scrollEl.scrollTop,
    999,
    'the card hover/press transform must not become a gallery scroll correction',
  );
});

for (const offsetTop of [136.125, 136.28125]) {
  test(`scroll anchoring preserves a ${offsetTop - 136}px row phase when scrollTop is quantized`, () => {
    const { context, scrollEl, containerEl, topSpacerEl, bottomSpacerEl } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    const trigger = context.createAlbumTitleButton(
      'fractional-anchor',
      { top: 136, bottom: 336 },
      'artist:all:Fractional Artist:0',
      'Fractional Album',
      '2026',
    );
    const originalClosest = trigger.closest?.bind(trigger);
    const row = {
      getBoundingClientRect: () => ({ top: 136, bottom: 336 }),
    };
    trigger.closest = selector => {
      if (selector === '.album-row') return row;
      return originalClosest?.(selector);
    };
    context.__albumTitleButtons = [trigger];
    topSpacerEl.style.height = '500px';
    bottomSpacerEl.style.height = '400px';
    let quantizedScrollTop = 5424;
    Object.defineProperty(scrollEl, 'scrollTop', {
      configurable: true,
      get: () => quantizedScrollTop,
      set: value => { quantizedScrollTop = Math.round(Number(value)); },
    });

    virtualGrid.restoreScrollAnchor({
      albumKey: 'fractional-anchor',
      albumName: 'Fractional Album',
      albumYear: '2026',
      sectionOccurrenceKey: 'artist:all:Fractional Artist:0',
      anchorBox: 'row',
      offsetTop,
      scrollLeft: 0,
      scrollTop: 5424,
    });

    assert.equal(scrollEl.scrollTop, 5424);
    assert.equal(topSpacerEl.style.height, '500px');
    assert.equal(bottomSpacerEl.style.height, '400px');
    assert.equal(containerEl.style.translate, `0 ${offsetTop - 136}px`);
  });
}

for (const scenario of ['visible title', 'visible artwork', 'renamed key', 'removed occurrence']) {
test(`scroll anchoring restores the captured trigger for ${scenario}`, () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionKey = 'artist:all:Anchor Artist:0';
  const artboxVisible = scenario === 'visible artwork';
  const artbox = context.createAlbumTitleButton('same-album', artboxVisible ? { top: 20, bottom: 300 } : { top: -300, bottom: -20 }, sectionKey, 'Same Album', '2026');
  const title = context.createAlbumTitleButton('same-album', artboxVisible ? { top: 320, bottom: 342 } : { top: 20, bottom: 42 }, sectionKey, 'Same Album', '2026');
  artbox.matches = (selector) => selector === '.album-card__artbox-trigger';
  title.matches = (selector) => selector === '.album-title-button';
  context.__albumTitleButtons = [artbox, title];
  scrollEl.scrollTop = 1000;
  const anchor = virtualGrid.captureScrollAnchor();
  assert.equal(anchor.offsetTop, 20, 'Capture must choose the first visible trigger');
  assert.equal(anchor.triggerKind, artboxVisible ? 'artbox' : 'title');
  if (scenario === 'renamed key') {
    artbox.albumKey = 'new-request-key';
    title.albumKey = 'new-request-key';
  } else if (scenario === 'removed occurrence') {
    artbox.sectionOccurrenceKey = 'artist:all:Other Artist:1';
    title.sectionOccurrenceKey = 'artist:all:Other Artist:1';
    virtualGrid.sections = [];
  }

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 1000, 'Restoring unchanged DOM must preserve the same trigger and viewport offset');
});
}

test('scroll anchoring keeps the gallery at the top when startup hydration moves the first card', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionKey = 'artist:all:Startup Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'startup-album', { top: 40, bottom: 340 }, sectionKey,
  )];
  scrollEl.scrollTop = 0;
  const anchor = virtualGrid.captureScrollAnchor();

  // Full hydration can insert artist sections ahead of the preview's first card.
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'startup-album', { top: 329, bottom: 629 }, sectionKey,
  )];
  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 0, 'Startup must retain the root position, not follow the preview card');
});

test('scroll anchoring follows the same visible album when a scan changes its request key', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionOccurrenceKey = 'artist:all:E2E Rarity Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'sparse-year-before-scan',
    { top: 80, bottom: 518 },
    sectionOccurrenceKey,
    'Sparse Year Edit Fixture',
  )];
  scrollEl.scrollTop = 4200;

  const anchor = virtualGrid.captureScrollAnchor();
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'sparse-year-after-scan',
    { top: 240, bottom: 678 },
    sectionOccurrenceKey,
    'Sparse Year Edit Fixture',
  )];
  virtualGrid.sections = [{ kind: 'artist', sectionKey: 'all:E2E Rarity Artist:0' }];

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 4360);
});

test('scroll anchoring keeps the same release year when duplicate album names survive a scan', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionOccurrenceKey = 'artist:all:E2E Rarity Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'sparse-year-before-scan',
    { top: 80, bottom: 518 },
    sectionOccurrenceKey,
    'Sparse Year Edit Fixture',
    '2004',
  )];
  scrollEl.scrollTop = 4200;

  const anchor = virtualGrid.captureScrollAnchor();
  context.__albumTitleButtons = [
    context.createAlbumTitleButton(
      'sparse-year-before-scan',
      { top: 240, bottom: 678 },
      sectionOccurrenceKey,
      'Sparse Year Edit Fixture',
      '2014',
    ),
    context.createAlbumTitleButton(
      'sparse-year-after-scan',
      { top: 720, bottom: 1158 },
      sectionOccurrenceKey,
      'Sparse Year Edit Fixture',
      '2004',
    ),
  ];
  virtualGrid.sections = [{ kind: 'artist', sectionKey: 'all:E2E Rarity Artist:0' }];

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 4840);
});

test('scroll anchoring restores an offscreen same-release card from the virtual section model', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionOccurrenceKey = 'artist:all:E2E Rarity Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'sparse-year-before-scan',
    { top: 80, bottom: 518 },
    sectionOccurrenceKey,
    'Sparse Year Edit Fixture',
    '2004',
  )];
  scrollEl.scrollTop = 4200;

  const anchor = virtualGrid.captureScrollAnchor();
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'sparse-year-before-scan',
    { top: 240, bottom: 678 },
    sectionOccurrenceKey,
    'Sparse Year Edit Fixture',
    '2014',
  )];
  virtualGrid.columns = 1;
  virtualGrid.sections = [{
    kind: 'artist',
    sectionKey: 'all:E2E Rarity Artist:0',
    top: 3000,
    blockOffsets: [0, 434],
    group: {
      albums: [
      { key: 'other-release-after-scan', name: 'Sparse Year Edit Fixture', year: 2014 },
        { key: 'sparse-year-after-scan', name: 'Sparse Year Edit Fixture', year: 2004 },
      ],
    },
  }];

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 3396);
});

test('scroll anchoring restores the exact offscreen release when title and year are duplicated', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionOccurrenceKey = 'artist:all:Duplicate Edition Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'duplicate-edition-b',
    { top: 80, bottom: 518 },
    sectionOccurrenceKey,
    'Duplicate Edition',
    '2004',
  )];
  scrollEl.scrollTop = 4200;

  const anchor = virtualGrid.captureScrollAnchor();
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'duplicate-edition-b',
    { top: 240, bottom: 678 },
    sectionOccurrenceKey,
    'Renamed Edition',
    '2014',
  )];
  virtualGrid.columns = 1;
  const albums = [
    { key: 'duplicate-edition-a', name: 'Duplicate Edition', year: 2004 },
    { key: 'duplicate-edition-b', name: 'Duplicate Edition', year: 2004 },
  ];
  const blocksData = virtualGrid.getBlocksForSection({ group: { albums } });
  virtualGrid.sections = [{
    kind: 'artist',
    sectionKey: 'all:Duplicate Edition Artist:0',
    top: 3000,
    blockOffsets: [0, 434],
    blocksData,
    group: { albums },
  }];

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 3396);
});

test('scroll anchoring preserves fractional phase for an offscreen modeled release', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionOccurrenceKey = 'artist:all:Fractional Offscreen Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'fractional-offscreen-release',
    { top: 79.75, bottom: 517.75 },
    sectionOccurrenceKey,
    'Fractional Offscreen Release',
    '2004',
  )];
  scrollEl.scrollTop = 4200;
  const anchor = virtualGrid.captureScrollAnchor();
  context.__albumTitleButtons = [];
  virtualGrid.columns = 1;
  const albums = [{
    key: 'fractional-offscreen-release',
    name: 'Fractional Offscreen Release',
    year: 2004,
  }];
  virtualGrid.sections = [{
    kind: 'artist',
    sectionKey: 'all:Fractional Offscreen Artist:0',
    top: 3000,
    blockOffsets: [434],
    blocksData: virtualGrid.getBlocksForSection({ group: { albums } }),
    group: { albums },
  }];
  let quantizedScrollTop = 4200;
  Object.defineProperty(scrollEl, 'scrollTop', {
    configurable: true,
    get: () => quantizedScrollTop,
    set: value => { quantizedScrollTop = Math.round(Number(value)); },
  });

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 3396);
  assert.equal(containerEl.style.translate, '0 -0.25px');
});

test('an anchor out of reach at the gallery end leaves the gallery at its end, never shifted away from it', () => {
  // A series returned to at its last albums: its rows were still shorter than their estimates, the anchor asked for
  // more than the scroll range, and the whole gallery stayed shifted by the rest with its last row undrawn.
  for (const [label, offsetTop, end] of [['past the end', -859.25, 5000], ['before the start', 6000, 0]]) {
    const { context, scrollEl, containerEl } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    const sectionOccurrenceKey = 'artist:all:Last Albums:0';
    let scrollTop = 4800;
    Object.defineProperties(scrollEl, {
      scrollHeight: { configurable: true, get: () => 5000 + scrollEl.clientHeight },
      scrollTop: { configurable: true, get: () => scrollTop, set: (value) => { scrollTop = Math.max(0, Math.min(5000, Math.round(value))); } },
    });
    context.__albumTitleButtons = [context.createAlbumTitleButton(
      'last-album', { top: 100, bottom: 500 }, sectionOccurrenceKey, 'Last Album', '2004')];

    virtualGrid.restoreOwnedScrollAnchor({
      ...virtualGrid.captureScrollAnchor(), offsetTop, albumKey: 'last-album', sectionOccurrenceKey });

    assert.equal(scrollEl.scrollTop, end, label);
    assert.equal(containerEl.style.translate || '', '', label);
  }
});

test('ordinary wheel intent preserves accumulated visual phase', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  scrollEl.scrollTop = 4200;
  virtualGrid.applyScrollAnchorVisualPhase(-120.25);

  virtualGrid.onUserScrollIntent({ type: 'wheel' });

  assert.equal(scrollEl.scrollTop, 4200);
  assert.equal(containerEl.style.translate, '0 -120.25px');
});

function createSettleClockContext() {
  const runtime = createRuntimeContext();
  const clock = { now: 1000 };
  runtime.context.performance = { now: () => clock.now };
  const frames = [];
  runtime.context.scheduleBrowserAnimationFrame = (callback) => {
    frames.push(callback);
    return frames.length;
  };
  const virtualGrid = vm.runInContext('virtualGrid', runtime.context);
  virtualGrid.scheduleMeasureRows = () => {};
  return { ...runtime, clock, frames, virtualGrid };
}

// The browser gives the cards their phone size before scripts hear of the narrower window: read then, the card at the
// gallery's top is another album's.
test('the place the gallery rested at outlives cards of another size, as the same share of the same card', () => {
  const { context, scrollEl, virtualGrid } = createSettleClockContext();
  const occurrence = 'artist:all:Anchor Artist:0';
  const albums = [{ key: 'noted' }, { key: 'later' }];
  virtualGrid.sectionByRenderedKey = new Map([[occurrence, { kind: 'artist', group: { albums } }]]);
  const card = (key, top, bottom) => context.createAlbumTitleButton(key, { top, bottom, height: bottom - top }, occurrence, key, '2001');
  virtualGrid.anchoredCard = place => context.__albumTitleButtons.find(button => button.albumKey === place?.albumKey) || null;
  let reads = 0;
  const capture = virtualGrid.captureScrollAnchor;
  virtualGrid.captureScrollAnchor = function counted(...given) { reads += 1; return capture.apply(this, given); };
  const settle = () => context.__scheduledBrowserTimeouts.findLast(timer => timer.delay === 96).callback();
  const galleryTop = scrollEl.getBoundingClientRect().top;

  scrollEl.scrollTop = 1500;
  context.__albumTitleButtons = [card('noted', galleryTop - 180, galleryTop + 60), card('later', galleryTop + 80, galleryTop + 320)];
  virtualGrid.onScroll();
  assert.equal(virtualGrid.getRestingPlace(), null, 'a scrolling gallery has no place yet');
  settle();
  assert.equal(reads, 1, 'one read for one scroll');
  assert.equal(virtualGrid.getRestingPlace().albumKey, 'noted');

  // Phone-sized cards: "noted" is above the gallery's top, "later" stands there.
  context.__albumTitleButtons = [card('noted', galleryTop - 300, galleryTop - 200), card('later', galleryTop - 40, galleryTop + 60)];
  assert.equal(capture.call(virtualGrid).albumKey, 'later');
  const place = virtualGrid.getRestingPlace();
  assert.equal(place.albumKey, 'noted');
  virtualGrid.restoreScrollAnchor(place);
  // Three quarters of the card were above the top, and are again: 75 of its 100 px.
  assert.equal(scrollEl.scrollTop, 1500 - 300 + 75);

  // The scroll that restoring caused is the app's own: the place is kept, and not read again.
  context.__albumTitleButtons = [card('noted', galleryTop - 75, galleryTop + 25), card('later', galleryTop + 65, galleryTop + 165)];
  const ownScroll = () => {
    virtualGrid._pendingStabilizationScroll = { generation: virtualGrid._stabilizeGeneration, scrollTop: scrollEl.scrollTop, scrollLeft: Number(scrollEl.scrollLeft || 0) };
    virtualGrid.onScroll();
    settle();
  };
  reads = 0;
  ownScroll();
  assert.equal(virtualGrid.getRestingPlace(), place);
  assert.equal(reads, 0);

  // The app brings the gallery to another album without a scroll of the user's: that is the place now.
  scrollEl.scrollTop = 1500;
  context.__albumTitleButtons = [card('noted', galleryTop - 300, galleryTop - 200), card('later', galleryTop - 40, galleryTop + 60)];
  ownScroll();
  assert.equal(virtualGrid.getRestingPlace().albumKey, 'later');
  assert.equal(reads, 1);

  // An album that has left its section is no place to go back to.
  albums.pop();
  assert.equal(virtualGrid.getRestingPlace(), null);
  albums.push({ key: 'later' });
  assert.equal(virtualGrid.getRestingPlace().albumKey, 'later');

  // The next scroll makes a place of its own.
  virtualGrid._pendingStabilizationScroll = null;
  virtualGrid.onScroll();
  assert.equal(virtualGrid.getRestingPlace(), null);
});

test('a gallery the app brings to an artist rests there, and a new view leaves the place behind', () => {
  const { context, scrollEl, virtualGrid } = createSettleClockContext();
  const groups = ['First', 'Second', 'Third'].map(artist => ({ artist, albums: Array.from({ length: 30 }, (_, index) => ({ key: `${artist}-${index}`, name: `${artist} ${index}` })) }));
  virtualGrid.setGroups([], [], groups, { showArtistSectionHeaders: true });
  assert.equal(virtualGrid.scrollToArtist('Second'), true);
  assert.ok(scrollEl.scrollTop > 0);
  assert.equal(virtualGrid.isPendingStabilizationScroll(), false, 'read like a scroll of the user\'s');
  virtualGrid.captureScrollAnchor = () => ({ albumKey: 'Second-0', offsetTop: 0, sectionOccurrenceKey: virtualGrid.sections[1].renderedKey || [...virtualGrid.sectionByRenderedKey.keys()][1] });
  virtualGrid.onScroll();
  context.__scheduledBrowserTimeouts.findLast(timer => timer.delay === 96).callback();
  assert.equal(virtualGrid.getRestingPlace()?.albumKey, 'Second-0');
  virtualGrid.setGroups([], [], groups.slice(2), { showArtistSectionHeaders: true });
  assert.equal(virtualGrid.getRestingPlace(), null);
});

test('a change between the wide and the phone layout draws the gallery at the place it rested at', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'mobile-navigation.js'), 'utf8');
  const body = source.match(/const applyLayoutProfileChange = (\(\) => \{[\s\S]*?\r?\n  \});/)[1];
  for (const place of [{ albumKey: 'noted' }, null]) {
    const drawn = [];
    const nothing = () => {};
    const change = vm.runInNewContext(`(${body})`, {
      window: {}, state: {}, syncLayout: nothing, syncMobileHome: nothing, restorePlayerAppearance: nothing, updatePlayerUi: nothing,
      virtualGrid: { recalculate: nothing, getRestingPlace: () => place }, renderArtistGroups: options => drawn.push(options),
    });
    change();
    assert.equal(drawn.length, 1);
    assert.equal(drawn[0].preserveScroll, true);
    assert.equal(drawn[0].semanticScrollAnchor, place || undefined);
  }
});

test('a settle timer delayed by a blocked main thread settles on the next frame', () => {
  const { context, clock, frames, virtualGrid } = createSettleClockContext();

  virtualGrid.onUserScrollIntent({ type: 'wheel' });
  const settleTimer = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(settleTimer.delay, 96);

  clock.now += 96 + 400;
  settleTimer.callback();
  assert.equal(virtualGrid.isScrollSettled, false, 'a stalled timer must not settle the gesture at once');
  assert.equal(frames.length, 1);

  frames[0]();
  assert.equal(virtualGrid.isScrollSettled, true);
});

test('wheel input queued behind a stall restarts the settle window', () => {
  const { context, clock, frames, virtualGrid } = createSettleClockContext();

  virtualGrid.onUserScrollIntent({ type: 'wheel' });
  clock.now += 96 + 400;
  context.__scheduledBrowserTimeouts.at(-1).callback();
  virtualGrid.onUserScrollIntent({ type: 'wheel' });

  assert.deepEqual(context.canceledBrowserAnimationFrames.slice(-1), [1]);
  assert.equal(virtualGrid._settleRecheckFrame, 0);
  assert.equal(virtualGrid.isScrollSettled, false);
  assert.equal(frames.length, 1);
});

test('a settle timer firing on time settles the scroll', () => {
  const { context, clock, frames, virtualGrid } = createSettleClockContext();

  virtualGrid.onUserScrollIntent({ type: 'wheel' });
  clock.now += 96 + 10;
  context.__scheduledBrowserTimeouts.at(-1).callback();

  assert.equal(virtualGrid.isScrollSettled, true);
  // Settled at once, with no recheck frame; only the settled cards' detail prewarm may ask for frames.
  assert.equal(virtualGrid._settleRecheckFrame, 0);
  assert.equal(frames.length, virtualGrid._albumDetailPrewarmRaf ? 1 : 0);
});

test('ordinary scrolling preserves visual phase at the clamped gallery end', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  let scrollTop = 5000;
  Object.defineProperty(scrollEl, 'scrollTop', {
    configurable: true,
    get: () => scrollTop,
    set: value => { scrollTop = Math.max(0, Math.min(5000, Number(value))); },
  });
  virtualGrid.applyScrollAnchorVisualPhase(-120.25);

  virtualGrid.onUserScrollIntent({ type: 'wheel' });
  assert.equal(scrollTop, 5000);
  assert.equal(containerEl.style.translate, '0 -120.25px');

  scrollTop = 4900;
  virtualGrid.onScroll();
  assert.equal(scrollTop, 4900);
  assert.equal(containerEl.style.translate, '0 -120.25px');

  scrollTop = 4900;
  virtualGrid.onScroll();
  assert.equal(scrollTop, 4900);
  assert.equal(containerEl.style.translate, '0 -120.25px');
});

test('non-preserving gallery reset clears accumulated visual anchor phase', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  scrollEl.scrollTop = 4200;
  virtualGrid.applyScrollAnchorVisualPhase(-0.25);

  virtualGrid.setGroups([], [], [], { preserveScroll: false });

  assert.equal(scrollEl.scrollTop, 0);
  assert.equal(virtualGrid._scrollAnchorVisualPhase, 0);
  assert.equal(containerEl.style.translate, '');
});

function boxlessScrollerAt(scrollEl, scrollTop) {
  // A scroller without a layout box keeps its offset and ignores a write, as Chrome does.
  let offset = scrollTop;
  let laidOut = false;
  Object.defineProperty(scrollEl, 'scrollTop', {
    configurable: true,
    get: () => offset,
    set: (value) => { if (laidOut) offset = Number(value); },
  });
  const layoutRect = scrollEl.getBoundingClientRect;
  scrollEl.getBoundingClientRect = () => (laidOut
    ? layoutRect.call(scrollEl)
    : { top: 0, right: 0, bottom: 0, left: 0, width: 0, height: 0 });
  return { layOut: () => { laidOut = true; } };
}

function fakeResizeObservers(context) {
  const observers = [];
  context.ResizeObserver = class {
    constructor(callback) { this.callback = callback; this.targets = new Set(); observers.push(this); }
    observe(target) { this.targets.add(target); }
    unobserve(target) { this.targets.delete(target); }
    disconnect() { this.targets.clear(); }
  };
  // After layout and before paint, as the browser delivers them.
  return { deliver: () => observers.forEach((observer) => observer.targets.size && observer.callback([], observer)) };
}

test('a new artist selected while the gallery scroller has no layout paints its first laid-out frame at the top', () => {
  // FTC-ALBUM-DETAILS-021: the reset to the top fell on a scroller without a box, so the new artist's first
  // frame painted at the previous artist's place (2816 of 3570) and jumped to the top 170 ms later.
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  const layout = fakeResizeObservers(context);
  const scroller = boxlessScrollerAt(scrollEl, 2816);

  virtualGrid.setGroups([], [], [], { preserveScroll: false });
  assert.equal(scrollEl.scrollTop, 2816, 'the box-less scroller ignored the reset');

  scroller.layOut();
  layout.deliver();

  assert.equal(scrollEl.scrollTop, 0, 'the first laid-out frame is at the top');
  scrollEl.scrollTop = 900;
  layout.deliver();
  assert.equal(scrollEl.scrollTop, 900, 'once applied, the reset never moves a later scroll');
});

test('a gallery revealed after a new artist was selected is at the top before its bar reads the place', () => {
  // FTC-ALBUM-DETAILS-021 (owner): revealing the gallery resizes the grid and then resolves the bar from
  // scrollTop. Read at the previous artist's place, the bar named the family's last member ("Control
  // Signal Lead") in the first frame instead of the selected artist's family.
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  fakeResizeObservers(context);
  const scroller = boxlessScrollerAt(scrollEl, 2816);

  virtualGrid.setGroups([], [], [], { preserveScroll: false });
  scroller.layOut();
  virtualGrid.onResize();

  assert.equal(scrollEl.scrollTop, 0, 'the reveal reads the top, before any resize observation');
});

test('a preserved regroup before the scroller has layout cancels the pending reset to the top', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  const layout = fakeResizeObservers(context);
  const scroller = boxlessScrollerAt(scrollEl, 2816);

  virtualGrid.setGroups([], [], [], { preserveScroll: false });
  virtualGrid.setGroups([], [], [], { preserveScroll: true });
  scroller.layOut();
  layout.deliver();

  assert.equal(scrollEl.scrollTop, 2816);
});

test('scroll anchoring keeps exact stable identity when the release metadata changes', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionOccurrenceKey = 'artist:all:Renamed Release Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'stable-release',
    { top: 80, bottom: 518 },
    sectionOccurrenceKey,
    'Old Release Name',
    '2004',
  )];
  scrollEl.scrollTop = 4200;

  const anchor = virtualGrid.captureScrollAnchor();
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'stable-release',
    { top: 240, bottom: 678 },
    sectionOccurrenceKey,
    'Rendered Stale Release',
    '2014',
  )];
  virtualGrid.columns = 1;
  const albums = [
    { key: 'old-metadata-duplicate', name: 'Old Release Name', year: 2004 },
    { key: 'stable-release', name: 'Corrected Release Name', year: 2014 },
  ];
  const blocksData = virtualGrid.getBlocksForSection({ group: { albums } });
  virtualGrid.sections = [{
    kind: 'artist',
    sectionKey: 'all:Renamed Release Artist:0',
    top: 3000,
    blockOffsets: [0, 434],
    blocksData,
    group: { albums },
  }];

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 3396);
});

test('scroll anchoring restores an offscreen Featured On release from its modeled block', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const sectionOccurrenceKey = 'artist:all:Featured Artist:0';
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'featured-release',
    { top: 80, bottom: 518 },
    sectionOccurrenceKey,
    'Featured Release',
    '2004',
  )];
  scrollEl.scrollTop = 4200;

  const anchor = virtualGrid.captureScrollAnchor();
  context.__albumTitleButtons = [context.createAlbumTitleButton(
    'featured-release',
    { top: 240, bottom: 678 },
    sectionOccurrenceKey,
    'Renamed Featured Release',
    '2014',
  )];
  virtualGrid.columns = 2;
  const albums = [
    { key: 'owned-a', name: 'Owned A', artist_relationship: 'owned' },
    { key: 'featured-release', name: 'Featured Release', year: 2004, artist_relationship: 'featured' },
    { key: 'owned-b', name: 'Owned B', artist_relationship: 'owned' },
    { key: 'owned-c', name: 'Owned C', artist_relationship: 'owned' },
  ];
  const blocksData = virtualGrid.getBlocksForSection({ group: { albums } });
  virtualGrid.sections = [{
    kind: 'artist',
    sectionKey: 'all:Featured Artist:0',
    top: 3000,
    blockOffsets: [0, 434, 868, 920],
    blocksData,
    group: { albums },
  }];

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(scrollEl.scrollTop, 3882);
});

test('setGroups absolute scroll preservation restores captured numeric coordinates immediately and on the next frame', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 800;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  const anchorTrigger = context.createAlbumTitleButton(
    'absolute-scroll-album',
    { top: 40, bottom: 340 },
    'artist:all:Absolute Artist:0',
  );
  context.__albumTitleButtons = [anchorTrigger];
  virtualGrid.render = () => {
    scrollEl.scrollTop = 100;
    scrollEl.scrollLeft = 2;
    anchorTrigger.rect = { top: 240, bottom: 540 };
  };
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 842;
  scrollEl.scrollLeft = 27;

  virtualGrid.setGroups(
    [{
      artist: 'Absolute Artist',
      artist_display: 'Absolute Artist',
      albums: [{
        key: 'absolute-scroll-album',
        name: 'Absolute Scroll Album',
        album_artist: 'Absolute Artist',
        tracks: [],
      }],
    }],
    [],
    null,
    { preserveScroll: true, preserveAbsoluteScroll: true },
  );

  assert.deepEqual(
    { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop },
    { scrollLeft: 27, scrollTop: 842 },
    'absolute mode must restore the captured numeric coordinates immediately instead of following a shifted card anchor',
  );
  const restoreFrame = scheduledFrames.get(virtualGrid._scrollRestoreRaf);
  assert.equal(typeof restoreFrame, 'function');
  scrollEl.scrollTop = 101;
  scrollEl.scrollLeft = 3;
  restoreFrame();
  assert.deepEqual(
    { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop },
    { scrollLeft: 27, scrollTop: 842 },
    'absolute mode must restore the same captured coordinates in its next-frame stabilization',
  );
});

test('setGroups absolute scroll preservation can retain an explicit interaction-boundary coordinate', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 825;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 9592;
  scrollEl.scrollLeft = 37;

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollLeft: 11, scrollTop: 9040 },
  });

  assert.deepEqual(
    { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop },
    { scrollLeft: 11, scrollTop: 9040 },
  );
  scrollEl.scrollTop = 9592;
  scrollEl.scrollLeft = 37;
  scheduledFrames.get(virtualGrid._scrollRestoreRaf)?.();
  assert.deepEqual(
    { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop },
    { scrollLeft: 11, scrollTop: 9040 },
  );
});

test('settled setGroups scroll restoration rechecks root gallery pagination', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 900;
  let paginationChecks = 0;
  context.scheduleBrowserAnimationFrame = callback => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.loadNextRootGalleryPage = () => {
    paginationChecks += 1;
    return Promise.resolve(true);
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollLeft: 0, scrollTop: 9040 },
  });
  assert.equal(paginationChecks, 0, 'pagination must wait until scroll restoration settles');
  scheduledFrames.get(virtualGrid._scrollRestoreRaf)();

  assert.equal(paginationChecks, 1);
});

test('setGroups renders the immediate virtual window from the explicit preserved coordinate', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const renderedCoordinates = [];
  virtualGrid.render = () => {
    renderedCoordinates.push({
      scrollLeft: scrollEl.scrollLeft,
      scrollTop: scrollEl.scrollTop,
    });
  };
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 9592;
  scrollEl.scrollLeft = 37;

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollLeft: 11, scrollTop: 9040 },
  });

  assert.deepEqual(
    renderedCoordinates,
    [{ scrollLeft: 11, scrollTop: 9040 }],
    'the synchronous optimistic render must use the interaction-boundary coordinate, not a stale modal-era window',
  );
});

test('a row whose genres arrive later is measured again: they can give it a genre line', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const album = { album_artist: 'Example Artist', key: 'example-1', name: 'Example Album', tracks: [] };
  const keyOf = (...genres) => virtualGrid.getBlockMeasureKey({ kind: 'row', albums: [{ ...album, musicbrainz_genres: genres }] });
  assert.equal(keyOf(), virtualGrid.getBlockMeasureKey({ kind: 'row', albums: [album] }));
  assert.equal(keyOf('folk', 'idm'), keyOf('folk', 'house'), 'the same first genre and number');
  assert.equal(new Set([keyOf(), keyOf('folk'), keyOf('folk', 'idm'), keyOf('idm', 'folk')]).size, 4);
  album.album_preference = { rating: 9 };
  const rated = keyOf('folk');
  album.album_preference = null;
  assert.notEqual(rated, keyOf('folk'), 'a rating takes part of a phone card\'s genre line');
});

test('setGroups carries forward unchanged row measurements across optimistic regrouping', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  const buildAlbums = (artist, count) => Array.from({ length: count }, (_value, index) => ({
    album_artist: artist,
    key: `${artist.toLowerCase()}-${index + 1}`,
    name: `${artist} Album ${index + 1}`,
    tracks: [],
  }));
  const stableAlbums = buildAlbums('Stable Preceding Artist', 4);
  const editedAlbums = buildAlbums('Edited Artist', 4);

  virtualGrid.setGroups([], [], [{
    artist: 'Stable Preceding Artist',
    artist_display: 'Stable Preceding Artist',
    albums: stableAlbums,
  }, {
    artist: 'Edited Artist',
    artist_display: 'Edited Artist',
    albums: editedAlbums,
  }]);
  const stableSectionKey = 'all:Stable Preceding Artist:0';
  const editedSectionKey = 'all:Edited Artist:0';
  const stableSection = virtualGrid.sectionByKey.get(stableSectionKey);
  const stableMeasuredHeights = stableSection.blockHeights.map(() => 137);
  stableSection.blockHeights = stableMeasuredHeights.slice();
  stableSection.measuredBlockKeys = stableSection.blockMeasureKeys.slice();
  virtualGrid.recalculate();
  const editedTopBeforeRegroup = virtualGrid.sectionByKey.get(editedSectionKey).top;

  virtualGrid.setGroups([], [], [{
    artist: 'Stable Preceding Artist',
    artist_display: 'Stable Preceding Artist',
    albums: stableAlbums,
  }, {
    artist: 'Edited Artist',
    artist_display: 'Edited Artist',
    albums: [...editedAlbums, ...buildAlbums('Edited Artist', 1).map((album) => ({
      ...album,
      key: 'edited-artist-new',
      name: 'Edited Artist New Album',
    }))],
  }], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
  });

  assert.deepEqual(
    virtualGrid.sectionByKey.get(stableSectionKey).blockHeights,
    stableMeasuredHeights,
    'unchanged preceding rows must retain measured heights instead of reverting to the collapsed estimate',
  );
  assert.equal(
    virtualGrid.sectionByKey.get(editedSectionKey).top,
    editedTopBeforeRegroup,
    'an optimistic edit must not shift the edited section because unrelated preceding measurements were discarded',
  );
});

test('setGroups retains only measured row heights whose identities survive an inserted album', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  // Three columns: the two rows before the insertion keep their albums.
  virtualGrid.scrollEl.clientWidth = 760;
  const albums = Array.from({ length: 20 }, (_value, index) => ({
    album_artist: 'Virtualized Artist',
    key: `virtualized-${index + 1}`,
    name: `Virtualized Album ${index + 1}`,
    tracks: [],
  }));

  virtualGrid.setGroups([], [], [{
    artist: 'Virtualized Artist',
    artist_display: 'Virtualized Artist',
    albums,
  }]);
  const sectionKey = 'all:Virtualized Artist:0';
  const originalSection = virtualGrid.sectionByKey.get(sectionKey);
  const measuredHeights = originalSection.blockHeights.map((_height, index) => 371 + index);
  originalSection.blockHeights = measuredHeights.slice();
  originalSection.measuredBlockKeys = originalSection.blockMeasureKeys.slice();
  virtualGrid.recalculate();

  virtualGrid.setGroups([], [], [{
    artist: 'Virtualized Artist',
    artist_display: 'Virtualized Artist',
    albums: [
      ...albums.slice(0, 7),
      {
        album_artist: 'Virtualized Artist',
        key: 'virtualized-inserted',
        name: 'Virtualized Inserted Album',
        tracks: [],
      },
      {
        album_artist: 'Virtualized Artist',
        key: 'virtualized-inserted-second',
        name: 'Virtualized Inserted Album 2',
        tracks: [],
      },
      ...albums.slice(7),
    ],
  }], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
  });

  const regroupedSection = virtualGrid.sectionByKey.get(sectionKey);
  const estimatedRowHeight = measuredHeights[0];
  assert.deepEqual(
    Array.from(regroupedSection.blockHeights.slice(0, measuredHeights.length)),
    [...measuredHeights.slice(0, 2), ...Array(measuredHeights.length - 2).fill(estimatedRowHeight)],
    'changed downstream rows must keep their measured height as the provisional rerender geometry',
  );
  assert.equal(
    regroupedSection.blockHeights.at(-1),
    estimatedRowHeight,
    'a genuinely new trailing row should start from the current measured estimate',
  );
  assert.equal(
    regroupedSection.measuredBlockKeys[0],
    regroupedSection.blockMeasureKeys[0],
    'an unchanged row can remain measured',
  );
  assert.equal(
    regroupedSection.measuredBlockKeys[2],
    '',
    'a changed row must still be scheduled for remeasurement',
  );
});

test('setGroups retains unchanged measurements when an unrelated artist is inserted earlier', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  const buildGroup = (artist) => ({
    artist,
    artist_display: artist,
    albums: Array.from({ length: 4 }, (_value, index) => ({
      album_artist: artist,
      key: `${artist.toLowerCase()}-${index + 1}`,
      name: `${artist} Album ${index + 1}`,
      tracks: [],
    })),
  });
  const stableGroup = buildGroup('Stable Artist');

  virtualGrid.setGroups([], [], [stableGroup, buildGroup('Later Artist')]);
  const originalStableSection = virtualGrid.sectionByKey.get('all:Stable Artist:0');
  const stableMeasuredHeights = originalStableSection.blockHeights.map(() => 137);
  originalStableSection.blockHeights = stableMeasuredHeights.slice();
  originalStableSection.measuredBlockKeys = originalStableSection.blockMeasureKeys.slice();
  virtualGrid.recalculate();

  virtualGrid.setGroups([], [], [
    buildGroup('Inserted Artist'),
    stableGroup,
    buildGroup('Later Artist'),
  ], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
  });

  assert.deepEqual(
    virtualGrid.sectionByKey.get('all:Stable Artist:0').blockHeights,
    stableMeasuredHeights,
    'an unrelated insertion must not discard measurements for a semantically unchanged artist section',
  );
});

test('setGroups keeps an artist section identity stable when preceding artists disappear', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  const buildGroup = (artist) => ({
    artist,
    artist_display: artist,
    albums: [{
      album_artist: artist,
      key: `${artist.toLowerCase()}-album`,
      name: `${artist} Album`,
      tracks: [],
    }],
  });
  const stableGroup = buildGroup('Stable Artist');

  virtualGrid.setGroups([], [], [buildGroup('Removed Artist'), stableGroup]);
  const initialSectionKey = virtualGrid.sections.find(
    (section) => section.group?.artist === 'Stable Artist',
  )?.sectionKey;

  virtualGrid.setGroups([], [], [stableGroup], { preserveScroll: true });
  const refreshedSectionKey = virtualGrid.sections.find(
    (section) => section.group?.artist === 'Stable Artist',
  )?.sectionKey;

  assert.equal(
    refreshedSectionKey,
    initialSectionKey,
    'scan reconciliation must keep the same artist anchor when earlier artists leave the dataset',
  );
});

test('row measurement stabilization retains absolute coordinates after rendered anchors shift', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 850;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  const anchorTrigger = context.createAlbumTitleButton(
    'measured-absolute-album',
    { top: 50, bottom: 350 },
    'artist:all:Measured Artist:0',
  );
  context.__albumTitleButtons = [anchorTrigger];
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 1200;
  scrollEl.scrollLeft = 21;
  virtualGrid.setGroups(
    [{
      artist: 'Measured Artist',
      artist_display: 'Measured Artist',
      albums: [{
        key: 'measured-absolute-album',
        name: 'Measured Absolute Album',
        album_artist: 'Measured Artist',
        tracks: [],
      }],
    }],
    [],
    null,
    { preserveScroll: true, preserveAbsoluteScroll: true },
  );
  scheduledFrames.get(virtualGrid._scrollRestoreRaf)?.();

  const section = {
    sectionKey: 'artist:measured-absolute',
    blockHeights: [120],
    blockMeasureKeys: ['row:1:measured-absolute-album'],
    measuredBlockKeys: [''],
  };
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  context.__rows = [createMeasuredRow(section.sectionKey, 0, { rowHeight: 360 })];
  context.__rowSelectorQueryCount = 1;
  virtualGrid.render = () => {
    anchorTrigger.rect = { top: 250, bottom: 550 };
  };
  scrollEl.scrollTop = 1200;
  scrollEl.scrollLeft = 21;

  virtualGrid.measureRenderedRows();

  assert.deepEqual(
    { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop },
    { scrollLeft: 21, scrollTop: 1200 },
    'row-height reconciliation must retain absolute coordinates instead of following a shifted card anchor',
  );
  const stabilizeFrame = scheduledFrames.get(virtualGrid._stabilizeRaf);
  assert.equal(typeof stabilizeFrame, 'function');
  scrollEl.scrollTop = 111;
  scrollEl.scrollLeft = 4;
  stabilizeFrame();
  assert.deepEqual(
    { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop },
    { scrollLeft: 21, scrollTop: 1200 },
  );
});

test('a newer user scroll invalidates a pending absolute setGroups restoration', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 880;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 900;
  scrollEl.scrollLeft = 14;

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
  });
  const staleRestoreFrameId = virtualGrid._scrollRestoreRaf;
  const staleRestoreFrame = scheduledFrames.get(staleRestoreFrameId);
  assert.equal(typeof staleRestoreFrame, 'function');

  scrollEl.scrollTop = 1400;
  scrollEl.scrollLeft = 33;
  scrollEl.dispatchEvent({ type: 'wheel' });
  scrollEl.dispatchEvent({ type: 'scroll' });
  staleRestoreFrame();

  assert.ok(
    context.canceledBrowserAnimationFrames.includes(staleRestoreFrameId),
    'a newer user scroll must cancel the pending absolute restoration frame',
  );
  assert.deepEqual(
    { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop },
    { scrollLeft: 33, scrollTop: 1400 },
    'a stale absolute restoration callback must not snap back after newer user navigation',
  );
});

// FTC-TAGS-013 (hosted run 46210359627): a refresh rendered between a wheel event and the scroll it causes
// captured the pre-wheel position as its absolute restore, and that restore then undid the user's scroll.
test('an absolute setGroups restoration taken between a wheel and its scroll keeps the wheel scroll', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.scheduleBrowserAnimationFrame = () => 1;
  context.cancelBrowserAnimationFrame = () => {};
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 13018;

  scrollEl.dispatchEvent({ type: 'wheel' });
  virtualGrid.setGroups([], [], [], { preserveScroll: true, preserveAbsoluteScroll: true });
  scrollEl.scrollTop = 13584;
  scrollEl.dispatchEvent({ type: 'scroll' });

  assert.equal(scrollEl.scrollTop, 13584, 'the wheel scroll must not be reverted to the pre-wheel position');
  assert.equal(virtualGrid._absoluteScrollRestore, null, 'the wheel scroll supersedes the restoration');

  // Without a wheel, a stray scroll still yields to the pending restoration.
  virtualGrid.setGroups([], [], [], { preserveScroll: true, preserveAbsoluteScroll: true });
  scrollEl.scrollTop = 14000;
  scrollEl.dispatchEvent({ type: 'scroll' });
  assert.equal(scrollEl.scrollTop, 13584);
});

test('a newer user wheel cancels a pending relative setGroups restoration', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 920;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 900;
  virtualGrid.setGroups([], [], [], { preserveScroll: true });
  const staleRestoreFrameId = virtualGrid._scrollRestoreRaf;
  const staleRestoreFrame = scheduledFrames.get(staleRestoreFrameId);
  assert.equal(typeof staleRestoreFrame, 'function');

  scrollEl.scrollTop = 1400;
  scrollEl.dispatchEvent({ type: 'wheel' });
  staleRestoreFrame();

  assert.ok(context.canceledBrowserAnimationFrames.includes(staleRestoreFrameId));
  assert.equal(scrollEl.scrollTop, 1400);
});

test('touch scrolling cancels relative restoration scheduled after touchstart', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 940;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.restoreScrollAnchor = () => { scrollEl.scrollTop = 900; };
  scrollEl.scrollTop = 900;
  scrollEl.dispatchEvent({ type: 'touchstart' });
  virtualGrid.setGroups([], [], [], { preserveScroll: true });
  const staleRestoreFrameId = virtualGrid._scrollRestoreRaf;
  const staleRestoreFrame = scheduledFrames.get(staleRestoreFrameId);
  assert.equal(typeof staleRestoreFrame, 'function');

  scrollEl.scrollTop = 908;
  scrollEl.dispatchEvent({ type: 'scroll' });
  staleRestoreFrame();

  assert.ok(context.canceledBrowserAnimationFrames.includes(staleRestoreFrameId));
  assert.equal(scrollEl.scrollTop, 908);
});

test('explicit semantic preservation survives a pending scroll render during a presentation change', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = callback => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  const anchor = { scrollLeft: 0, scrollTop: 5320, albumKey: 'viewed-album', offsetTop: 12 };
  const restored = [];
  virtualGrid.captureScrollAnchor = () => anchor;
  virtualGrid.restoreScrollAnchor = value => {
    restored.push(value);
    // The same album occupies a different coordinate in the new presentation.
    scrollEl.scrollTop = 1720;
  };
  scrollEl.scrollTop = 5320;
  scrollEl.dispatchEvent({ type: 'scroll' });
  assert.ok(virtualGrid._raf, 'the old presentation still has a queued scroll render');

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: false,
  });
  scheduledFrames.at(-1)();

  assert.ok(restored.includes(anchor), 'restore the viewed album rather than obsolete coordinates');
  assert.equal(scrollEl.scrollTop, 1720);
});

test('background refresh uses a semantic anchor while a scroll render is pending', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = callback => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  const anchor = { scrollLeft: 0, scrollTop: 5320, albumKey: 'viewed-album', offsetTop: 12 };
  const restored = [];
  virtualGrid.captureScrollAnchor = () => anchor;
  virtualGrid.restoreScrollAnchor = value => {
    restored.push(value);
    scrollEl.scrollTop = 1720;
  };
  scrollEl.scrollTop = 5320;
  scrollEl.dispatchEvent({ type: 'scroll' });
  assert.ok(virtualGrid._raf, 'the current scroll still has a queued render');

  virtualGrid.setGroups([], [], [], { preserveScroll: true });
  scheduledFrames.at(-1)();

  assert.ok(restored.includes(anchor));
  assert.equal(scrollEl.scrollTop, 1720);
});

test('refreshed mobile parent restores its saved semantic anchor instead of the stale mounted card', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = callback => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  const departureAnchor = {
    scrollLeft: 0,
    scrollTop: 5320,
    albumKey: 'departure-album',
    sectionOccurrenceKey: 'artist:departure',
    offsetTop: 12,
  };
  const staleMountedAnchor = {
    ...departureAnchor,
    albumKey: 'album-now-at-old-coordinate',
    sectionOccurrenceKey: 'artist:wrong',
  };
  const restored = [];
  virtualGrid.captureScrollAnchor = () => staleMountedAnchor;
  virtualGrid.restoreScrollAnchor = anchor => restored.push(anchor);
  scrollEl.scrollTop = 5320;

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    semanticScrollAnchor: departureAnchor,
  });
  scheduledFrames.at(-1)();

  assert.ok(restored.includes(departureAnchor));
  assert.ok(!restored.includes(staleMountedAnchor));
});

test('newer user scroll invalidates a saved mobile parent semantic anchor before refresh applies', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = callback => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  const departureAnchor = {
    scrollLeft: 0,
    scrollTop: 5320,
    albumKey: 'departure-album',
    sectionOccurrenceKey: 'artist:departure',
    offsetTop: 12,
  };
  const liveAnchor = {
    ...departureAnchor,
    scrollTop: 6180,
    albumKey: 'newer-user-position',
    sectionOccurrenceKey: 'artist:newer',
  };
  const restored = [];
  virtualGrid.captureScrollAnchor = () => liveAnchor;
  virtualGrid.restoreScrollAnchor = anchor => restored.push(anchor);

  scrollEl.dispatchEvent({ type: 'touchstart', target: scrollEl, touches: [{}] });
  scrollEl.scrollTop = liveAnchor.scrollTop;
  scrollEl.dispatchEvent({ type: 'scroll' });
  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveMountedGalleryChildren: true,
    semanticScrollAnchor: departureAnchor,
    semanticScrollOwnerGeneration: 0,
  });

  assert.deepEqual(restored, []);
  assert.equal(virtualGrid._renderGeneration, 0);

  scrollEl.dispatchEvent({ type: 'touchend', target: scrollEl, touches: [] });
  const settle = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(typeof settle?.callback, 'function');
  settle.callback();
  scheduledFrames.at(-1)();

  assert.ok(restored.includes(liveAnchor));
  assert.ok(!restored.includes(departureAnchor));
});

test('delayed presentation measurement preserves mounted gallery children', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const section = {
    sectionKey: 'artist:presentation-measurement',
    blockHeights: [120],
    blockMeasureKeys: ['row:1:presentation-album'],
    measuredBlockKeys: [''],
  };
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  context.__rows = [createMeasuredRow(section.sectionKey, 0, { rowHeight: 360 })];
  context.__rowSelectorQueryCount = 1;
  virtualGrid.captureScrollAnchor = () => ({
    albumKey: 'presentation-album',
    offsetTop: 24,
    scrollLeft: 0,
    scrollTop: 4454,
  });
  virtualGrid.recalculate = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.stabilizeScrollAfterMeasurement = () => {};
  const renders = [];
  virtualGrid.render = (force, options) => renders.push({ force, options });

  virtualGrid.measureRenderedRows();

  assert.equal(renders.length, 1);
  assert.equal(renders[0].force, true);
  assert.equal(renders[0].options?.preserveExistingChildren, true);
});

test('mobile album return refresh preserves a jump-scroll coordinate while its virtual render is pending', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  let relativeAnchorCaptureCount = 0;
  virtualGrid.captureScrollAnchor = () => {
    relativeAnchorCaptureCount += 1;
    return { scrollLeft: 0, scrollTop: 320 };
  };
  virtualGrid.restoreScrollAnchor = (anchor) => {
    scrollEl.scrollTop = Number(anchor?.scrollTop || 0);
  };

  scrollEl.scrollTop = 5320;
  scrollEl.dispatchEvent({ type: 'scroll' });
  const pendingJumpRenderFrameId = virtualGrid._raf;
  assert.ok(pendingJumpRenderFrameId, 'jump scroll must still be awaiting its virtual render');

  assert.equal(
    virtualGrid.restoreOwnedAbsoluteScrollPosition({ scrollLeft: 0, scrollTop: 5320 }),
    true,
    'Back to Gallery must restore the retained mobile parent coordinate immediately',
  );

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveMountedGalleryChildren: true,
  });

  assert.ok(
    context.canceledBrowserAnimationFrames.includes(pendingJumpRenderFrameId),
    'the superseded pre-refresh render frame must be cancelled',
  );
  assert.equal(
    relativeAnchorCaptureCount,
    0,
    'refresh must not capture a relative anchor from the stale pre-jump DOM',
  );
  assert.equal(
    scrollEl.scrollTop,
    5320,
    'background pagination must retain the user-owned jump position',
  );
  scheduledFrames.at(-1)();
  assert.equal(
    scrollEl.scrollTop,
    5320,
    'the delayed settled restoration must not return to the stale pre-jump artist',
  );
});

test('mobile album return cancels a stale artist-selection reset before delayed measurement', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.restoreScrollAnchor = (anchor) => {
    scrollEl.scrollTop = Number(anchor?.scrollTop || 0);
  };

  virtualGrid._resetScrollAfterMeasure = true;
  scrollEl.scrollTop = 5320;
  assert.equal(
    virtualGrid.restoreOwnedAbsoluteScrollPosition({ scrollLeft: 0, scrollTop: 5320 }),
    true,
  );
  virtualGrid.stabilizeScrollAfterMeasurement(null);

  assert.equal(
    scrollEl.scrollTop,
    5320,
    'the restored gallery must own the viewport before a delayed artist-selection measurement',
  );
  scheduledFrames.at(-1)();
  assert.equal(
    scrollEl.scrollTop,
    5320,
    'the delayed stabilization frame must not replay the superseded reset-to-top intent',
  );
});

test('resumed wheel scrolling defers an already queued row measurement until settled', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  context.scheduleBrowserAnimationFrame = (callback) => {
    const id = scheduledFrames.size + 1;
    scheduledFrames.set(id, callback);
    return id;
  };
  let measurementCount = 0;
  virtualGrid.measureRenderedRows = () => { measurementCount += 1; };
  virtualGrid.scheduleMeasureRows(true);
  const queuedMeasurement = scheduledFrames.get(virtualGrid._measureRaf);

  scrollEl.dispatchEvent({ type: 'wheel' });
  scrollEl.scrollTop = 840;
  scrollEl.dispatchEvent({ type: 'scroll' });
  queuedMeasurement();
  assert.equal(measurementCount, 0, 'queued row reconciliation must defer after scrolling resumes');

  const settleTimer = context.__scheduledBrowserTimeouts
    .filter(({ delay }) => delay === 96).at(-1);
  settleTimer.callback();
  scheduledFrames.get(virtualGrid._measureRaf)();
  assert.equal(measurementCount, 1, 'deferred measurement must run after the quiet period');
});

test('wheel intent at a scroll boundary cancels and later resumes pending row measurement', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  context.scheduleBrowserAnimationFrame = callback => {
    const id = scheduledFrames.size + 1;
    scheduledFrames.set(id, callback);
    return id;
  };
  let measurementCount = 0;
  virtualGrid.measureRenderedRows = () => { measurementCount += 1; };
  virtualGrid.scheduleMeasureRows(true);
  const staleMeasurement = scheduledFrames.get(virtualGrid._measureRaf);
  scrollEl.dispatchEvent({ type: 'wheel' });
  staleMeasurement();
  assert.equal(measurementCount, 0, 'wheel intent must invalidate the queued measurement before scrolling');
  const settleTimer = context.__scheduledBrowserTimeouts
    .filter(({ delay }) => delay === 96).at(-1);
  assert.ok(settleTimer, 'measurement must resume even when the boundary prevents a scroll event');
  settleTimer.callback();
  scheduledFrames.get(virtualGrid._measureRaf)();
  assert.equal(measurementCount, 1);
});

test('mobile touch scrolling defers row measurement until the gesture ends', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  let measurementRequests = 0;
  virtualGrid.scheduleMeasureRows = () => {
    measurementRequests += 1;
  };

  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.scrollTop = 840;
  scrollEl.dispatchEvent({ type: 'scroll' });
  const gestureSettleTimer = context.__scheduledBrowserTimeouts.find(({ delay }) => delay === 96);
  assert.ok(gestureSettleTimer, 'scrolling must schedule a bounded settle check');

  gestureSettleTimer.callback();
  assert.equal(
    measurementRequests,
    0,
    'row measurement must not compete with a touch gesture that is still active',
  );

  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });
  const releaseSettleTimer = context.__scheduledBrowserTimeouts
    .filter(({ delay }) => delay === 96)
    .at(-1);
  assert.notEqual(
    releaseSettleTimer?.id,
    gestureSettleTimer.id,
    'touch release must start a fresh quiet-period check',
  );
  releaseSettleTimer.callback();
  assert.equal(measurementRequests, 1);
});

test('mobile touch start cancels a row measurement queued before the gesture', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  context.scheduleBrowserAnimationFrame = (callback) => {
    const id = scheduledFrames.size + 1;
    scheduledFrames.set(id, callback);
    return id;
  };
  let measurementCount = 0;
  virtualGrid.measureRenderedRows = () => {
    measurementCount += 1;
  };

  virtualGrid.scheduleMeasureRows(true);
  const preGestureFrameId = virtualGrid._measureRaf;
  const preGestureFrame = scheduledFrames.get(preGestureFrameId);
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });

  assert.ok(
    context.canceledBrowserAnimationFrames.includes(preGestureFrameId),
    'touch start must cancel row reconciliation queued before the gesture',
  );
  assert.equal(virtualGrid._measureRaf, null);
  preGestureFrame();
  assert.equal(measurementCount, 0, 'a cancelled frame must not alter layout during the swipe');

  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });
  const settleTimer = context.__scheduledBrowserTimeouts
    .filter(({ delay }) => delay === 96)
    .at(-1);
  settleTimer.callback();
  scheduledFrames.get(virtualGrid._measureRaf)();
  assert.equal(measurementCount, 1, 'the deferred measurement must run after touch release');
});

test('mobile album taps do not schedule scroll measurement on touch release', () => {
  const { context, scrollEl } = createRuntimeContext();

  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });

  assert.equal(
    context.__scheduledBrowserTimeouts.filter(({ delay }) => delay === 96).length,
    0,
  );
});

test('mobile multi-touch scrolling retains pending measurement until every touch ends', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  let measurementRequests = 0;
  virtualGrid.scheduleMeasureRows = () => {
    measurementRequests += 1;
  };

  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.dispatchEvent({ type: 'scroll' });
  const gestureSettleTimer = context.__scheduledBrowserTimeouts.find(({ delay }) => delay === 96);
  gestureSettleTimer.callback();
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}, {}] });
  scrollEl.dispatchEvent({ type: 'touchend', touches: [{}] });
  assert.equal(measurementRequests, 0);

  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });
  const releaseSettleTimer = context.__scheduledBrowserTimeouts
    .filter(({ delay }) => delay === 96)
    .at(-1);
  assert.notEqual(releaseSettleTimer?.id, gestureSettleTimer.id);
  releaseSettleTimer.callback();
  assert.equal(measurementRequests, 1);
});

test('an album-card click does not surrender pending absolute scroll restoration', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 890;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 2036;

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollLeft: 0, scrollTop: 2036 },
  });
  const restoreFrameId = virtualGrid._scrollRestoreRaf;
  const restoreFrame = scheduledFrames.get(restoreFrameId);
  assert.equal(typeof restoreFrame, 'function');

  scrollEl.dispatchEvent({
    type: 'pointerdown',
    target: { closest: () => ({ dataset: { albumKey: 'studio-records' } }) },
  });
  scrollEl.scrollTop = 1272;
  scrollEl.dispatchEvent({ type: 'scroll' });
  restoreFrame();

  assert.ok(
    !context.canceledBrowserAnimationFrames.includes(restoreFrameId),
    'clicking a gallery card must not cancel edit-owned scroll restoration',
  );
  assert.equal(
    scrollEl.scrollTop,
    2036,
    'browser reveal scrolling for a clicked card must not replace the edit-owned coordinate',
  );
});

test('setGroups absolute scroll mode skips discarded relative anchor capture work', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  let relativeAnchorCaptureCount = 0;
  virtualGrid.captureScrollAnchor = () => {
    relativeAnchorCaptureCount += 1;
    return { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop };
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 920;
  scrollEl.scrollLeft = 18;

  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
  });

  assert.equal(
    relativeAnchorCaptureCount,
    0,
    'absolute mode must not scan rendered cards or read anchor layout that it will discard',
  );
});

test('row measurement in absolute scroll mode skips discarded relative anchor capture work', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 1120;
  scrollEl.scrollLeft = 24;
  virtualGrid.setGroups([], [], [], {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
  });

  let relativeAnchorCaptureCount = 0;
  virtualGrid.captureScrollAnchor = () => {
    relativeAnchorCaptureCount += 1;
    return { scrollLeft: scrollEl.scrollLeft, scrollTop: scrollEl.scrollTop };
  };
  const section = {
    sectionKey: 'artist:absolute-measure-performance',
    blockHeights: [120],
    blockMeasureKeys: ['row:1:absolute-measure-performance'],
    measuredBlockKeys: [''],
  };
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  context.__rows = [createMeasuredRow(section.sectionKey, 0, { rowHeight: 360 })];
  context.__rowSelectorQueryCount = 1;

  virtualGrid.measureRenderedRows();

  assert.equal(
    relativeAnchorCaptureCount,
    0,
    'absolute measurement stabilization must not perform relative DOM anchor scans/layout reads',
  );
});

test('row measurement reconciliation retains the settled scroll render owner', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 980;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  virtualGrid.setGroups(
    [{
      artist: 'Measured Scroll Artist',
      artist_display: 'Measured Scroll Artist',
      albums: [{
        key: 'measured-scroll-album',
        name: 'Measured Scroll Album',
        album_artist: 'Measured Scroll Artist',
        tracks: [],
      }],
    }],
    [],
    null,
    { preserveScroll: true },
  );
  scrollEl.scrollTop = 2735;
  virtualGrid.onScroll();
  const scrollRenderFrameId = virtualGrid._raf;
  scheduledFrames.get(scrollRenderFrameId)();

  const section = virtualGrid.sections.find((candidate) => candidate.kind === 'artist');
  section.blockHeights = [120];
  section.blockMeasureKeys = ['row:1:measured-scroll-album'];
  section.measuredBlockKeys = [''];
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  const measuredRows = [createMeasuredRow(section.sectionKey, 0, { rowHeight: 360 })];
  const originalQuerySelectorAll = containerEl.querySelectorAll.bind(containerEl);
  containerEl.querySelectorAll = (selector) => (
    selector === '.album-row[data-section-key][data-block-index]'
      ? measuredRows
      : originalQuerySelectorAll(selector)
  );
  virtualGrid.render = () => {
    context.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender = {
      renderGeneration: virtualGrid._renderGeneration,
      renderRafOwner: Number(virtualGrid._activeRenderRafOwner || 0),
      viewportTop: scrollEl.scrollTop,
    };
  };
  virtualGrid.measureRenderedRows();

  const diagnostics = context.__ALBUM_HAVEN_VIRTUAL_GRID__;
  assert.equal(diagnostics.latestMeasurement.changed, true);
  assert.equal(section.blockHeights[0], 360);
  assert.equal(diagnostics.latestScroll.renderRafOwner, scrollRenderFrameId);
  assert.equal(diagnostics.latestRender.renderRafOwner, scrollRenderFrameId);
  assert.equal(diagnostics.latestRender.renderGeneration, diagnostics.latestScroll.renderGeneration);
});

test('settled scroll restore does not supersede a newer pending scroll render owner', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 985;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  virtualGrid.scheduleVisibleAlbumDetailPrewarm = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.captureScrollAnchor = () => ({ albumKey: 'measured-scroll-album' });
  virtualGrid.restoreScrollAnchor = () => { scrollEl.scrollTop = 566; };
  scrollEl.scrollTop = 603;
  virtualGrid.setGroups(
    [{
      artist: 'Measured Scroll Artist',
      artist_display: 'Measured Scroll Artist',
      albums: [{
        key: 'measured-scroll-album',
        name: 'Measured Scroll Album',
        album_artist: 'Measured Scroll Artist',
        tracks: [],
      }],
    }],
    [],
    null,
    { preserveScroll: true },
  );
  const scrollRestoreFrameId = virtualGrid._scrollRestoreRaf;
  scrollEl.scrollTop = 566;
  virtualGrid.onScroll();
  const scrollRenderFrameId = virtualGrid._raf;
  scheduledFrames.get(scrollRestoreFrameId)();
  scheduledFrames.get(scrollRenderFrameId)();

  const diagnostics = context.__ALBUM_HAVEN_VIRTUAL_GRID__;
  assert.equal(diagnostics.latestScroll.renderRafOwner, scrollRenderFrameId);
  assert.equal(diagnostics.latestRender.renderRafOwner, scrollRenderFrameId);
});

test('same-viewport rerenders retain the settled scroll render owner', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 990;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  virtualGrid.setGroups(
    [{
      artist: 'Settled Scroll Artist',
      artist_display: 'Settled Scroll Artist',
      albums: [{
        key: 'settled-scroll-album',
        name: 'Settled Scroll Album',
        album_artist: 'Settled Scroll Artist',
        tracks: [],
      }],
    }],
    [],
    null,
    { preserveScroll: true },
  );
  scrollEl.scrollTop = 1020;
  virtualGrid.onScroll();
  const scrollRenderFrameId = virtualGrid._raf;
  scheduledFrames.get(scrollRenderFrameId)();
  virtualGrid.render(true);

  const diagnostics = context.__ALBUM_HAVEN_VIRTUAL_GRID__;
  assert.equal(diagnostics.latestScroll.scrollTop, 1020);
  assert.equal(diagnostics.latestRender.viewportTop, 1020);
  assert.equal(diagnostics.latestRender.renderRafOwner, scrollRenderFrameId);
});

test('non-scrollable regrouping publishes a settled viewport render owner', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 995;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  const runScheduledFrames = () => {
    while (scheduledFrames.size) {
      const [frameId, callback] = scheduledFrames.entries().next().value;
      scheduledFrames.delete(frameId);
      callback();
    }
  };
  const group = (artist, album) => ({
    artist,
    artist_display: artist,
    albums: [{
      key: `${artist}:${album}`,
      name: album,
      album_artist: artist,
      tracks: [],
    }],
  });

  virtualGrid.setGroups([group('Initial Artist', 'Initial Album')], [], null, {});
  runScheduledFrames();
  virtualGrid.setGroups([], [group('Filtered Artist', 'Only Album')], null, {
    preserveScroll: true,
  });
  runScheduledFrames();

  const diagnostics = context.__ALBUM_HAVEN_VIRTUAL_GRID__;
  assert.equal(diagnostics.latestMeasurement.changed, false);
  assert.equal(diagnostics.latestScroll.renderGeneration, virtualGrid._renderGeneration);
  assert.ok(diagnostics.latestScroll.renderRafOwner > 0);
  assert.equal(
    diagnostics.latestRender.renderRafOwner,
    diagnostics.latestScroll.renderRafOwner,
  );
  assert.equal(diagnostics.latestRender.renderGeneration, virtualGrid._renderGeneration);
  assert.equal(diagnostics.latestScroll.scrollTop, 0);
  assert.equal(diagnostics.latestRender.viewportTop, 0);
  assert.equal(diagnostics.latestMeasurement.scrollTop, 0);
});

test('scroll render timer completes a pending frame when animation frames are starved', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 1000;
  virtualGrid.scheduleVisibleAlbumDetailPrewarm = () => {};
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  virtualGrid.setGroups(
    [{
      artist: 'Starved Frame Artist',
      artist_display: 'Starved Frame Artist',
      albums: Array.from({ length: 12 }, (_value, index) => ({
        key: `starved-frame-album-${index + 1}`,
        name: `Starved Frame Album ${index + 1}`,
        album_artist: 'Starved Frame Artist',
        tracks: [],
      })),
    }],
    [],
    null,
    { preserveScroll: true },
  );
  const pendingMeasurementFrameId = virtualGrid._measureRaf;
  const pendingScrollRestoreFrameId = virtualGrid._scrollRestoreRaf;
  scrollEl.scrollTop = 510;
  virtualGrid.onScroll();
  const scrollRenderFrameId = virtualGrid._raf;
  const fallback = context.__scheduledBrowserTimeouts.find(({ delay }) => delay === 100);

  assert.ok(fallback, 'expected a bounded scroll-render fallback timer');
  fallback.callback();

  const diagnostics = context.__ALBUM_HAVEN_VIRTUAL_GRID__;
  assert.equal(diagnostics.latestScroll.scrollTop, 510);
  assert.equal(diagnostics.latestRender.viewportTop, 510);
  assert.equal(diagnostics.latestRender.renderRafOwner, scrollRenderFrameId);
  assert.equal(virtualGrid._raf, null);
  assert.deepEqual(context.canceledBrowserAnimationFrames, [
    pendingScrollRestoreFrameId,
    pendingMeasurementFrameId,
    scrollRenderFrameId,
  ]);

  scheduledFrames.get(scrollRenderFrameId)();
  assert.equal(diagnostics.latestRender.renderRafOwner, scrollRenderFrameId);
});

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const albumKey = 'repeated-album';
  const capturedOccurrenceKey = 'artist:all:Captured Artist:2';
  const renderedDuplicateOccurrenceKey = 'artist:all:Rendered Duplicate:0';
  const capturedSection = { kind: 'artist', sectionKey: 'all:Captured Artist:2' };
  const renderedDuplicateSection = { kind: 'artist', sectionKey: 'all:Rendered Duplicate:0' };
  const renderedDuplicate = context.createAlbumTitleButton(
    albumKey,
    { top: 240, bottom: 678 },
    renderedDuplicateOccurrenceKey,
  );
  const anchor = {
    albumKey,
    sectionOccurrenceKey: capturedOccurrenceKey,
    scrollLeft: 0,
    scrollTop: 7601,
    offsetTop: 0,
  };
  virtualGrid.sections = [capturedSection, renderedDuplicateSection];
  context.__albumTitleButtons = [renderedDuplicate];
  scrollEl.scrollTop = anchor.scrollTop;

  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(
    scrollEl.scrollTop,
    anchor.scrollTop,
    'an off-DOM captured occurrence that remains in the grid model must preserve the numeric anchor',
  );

  virtualGrid.sections = [renderedDuplicateSection];
  virtualGrid.restoreScrollAnchor(anchor);

  assert.equal(
    scrollEl.scrollTop,
    anchor.scrollTop + 240,
    'a duplicate album-key occurrence may become the fallback only after the captured occurrence leaves the model',
  );
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const primaryGroups = [
    {
      artist: 'Broadcast',
      artist_display: 'Broadcast',
      albums: [
        { key: 'tender-buttons', name: 'Tender Buttons', album_artist: 'Broadcast', album_rating: 10, tracks: [] },
      ],
    },
  ];
  const familyGroups = [
    {
      artist: 'Trish Keenan',
      artist_display: 'Trish Keenan',
      albums: [
        { pathSignature: 'solo-path', name: 'Solo', album_artist: 'Trish Keenan', album_rating: 8, tracks: [] },
      ],
    },
  ];
  virtualGrid.setGroups(primaryGroups, familyGroups, null, {});
  assert.equal(virtualGrid.sections[0].kind, 'artist');
  assert.equal(virtualGrid.sections[0].group.artist, 'Broadcast');
  assert.equal(virtualGrid.sections[0].group.albums.length, 1);
  assert.equal(virtualGrid.sections[1].title, 'Family');
  assert.equal(virtualGrid.sections[1].albumCount, 1);
  assert.equal(virtualGrid.sections[2].group.artist, 'Trish Keenan');
  assert.equal(virtualGrid.sections[2].group.albums.length, 1);
  assert.match(virtualGrid.renderSection(virtualGrid.sections[0], 0, Number.POSITIVE_INFINITY), /Broadcast[\s\S]*1 album/);
  assert.match(virtualGrid.renderSection(virtualGrid.sections[1], 0, Number.POSITIVE_INFINITY), /Family[\s\S]*1 album/);
  assert.match(virtualGrid.renderSection(virtualGrid.sections[2], 0, Number.POSITIVE_INFINITY), /Trish Keenan[\s\S]*1 album/);
  assert.equal(context.getIndexedAlbum('tender-buttons')?.name, 'Tender Buttons');
  assert.equal(context.getIndexedAlbum('solo-path')?.name, 'Solo');
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);

  const firstToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
  const secondToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();

  assert.deepEqual(context.galleryCoverSchedulerSuspends, ['utility-modal-preemption']);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(firstToken), true);
  assert.equal(context.galleryCoverSchedulerResumes, 0);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(secondToken), true);
  assert.equal(context.galleryCoverSchedulerResumes, 1);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(firstToken), false);
  assert.equal(context.galleryCoverSchedulerResumes, 1);
}

test('cover suspension remains until pending grid settlement finishes', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  const token = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
  virtualGrid._measureTimeout = 7;

  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(token), true);
  assert.equal(context.galleryCoverSchedulerResumes, 0);
  assert.equal(scheduledFrames.length, 1);

  virtualGrid._measureTimeout = null;
  scheduledFrames.shift()();

  assert.equal(context.galleryCoverSchedulerResumes, 1);
});

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);

  const firstToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
  const secondToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();

  assert.deepEqual(context.galleryCoverSchedulerSuspends, ['utility-modal-preemption']);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(secondToken), true);
  assert.equal(context.galleryCoverSchedulerResumes, 0);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(firstToken), true);
  assert.equal(context.galleryCoverSchedulerResumes, 1);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(secondToken), false);
  assert.equal(context.galleryCoverSchedulerResumes, 1);
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);

  const firstToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
  const secondToken = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();

  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(9999), false);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(), false);
  assert.equal(context.galleryCoverSchedulerResumes, 0);

  virtualGrid.destroy();

  assert.equal(context.galleryCoverSchedulerResumes, 1);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(firstToken), false);
  assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(secondToken), false);
  assert.equal(context.galleryCoverSchedulerResumes, 1);
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const groups = [{
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: [{ key: 'joseph', name: 'Joseph', album_artist: 'Neal Morse', tracks: [] }],
  }];
  const scheduledFrames = new Map();
  let nextFrameId = 40;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  scrollEl.scrollTop = 480;
  const staleRenderFrameId = context.scheduleBrowserAnimationFrame(() => {
    scrollEl.scrollTop = 480;
  });
  const staleMeasureFrameId = context.scheduleBrowserAnimationFrame(() => {
    scrollEl.scrollTop = 480;
  });
  virtualGrid._raf = staleRenderFrameId;
  virtualGrid._measureRaf = staleMeasureFrameId;
  virtualGrid._measureTimeout = 43;
  virtualGrid.render = () => {
    scrollEl.scrollTop = 480;
  };
  let restoredMeasuredAnchor = false;
  virtualGrid.restoreScrollAnchor = () => {
    restoredMeasuredAnchor = true;
    scrollEl.scrollTop = 842;
  };

  virtualGrid.setGroups(groups, [], null, {});
  scrollEl.scrollTop = 842;
  virtualGrid.stabilizeScrollAfterMeasurement({ scrollTop: 842 });
  const currentFrameIds = [...scheduledFrames.keys()].filter((frameId) => (
    frameId !== staleRenderFrameId && frameId !== staleMeasureFrameId
  ));
  currentFrameIds.forEach((frameId) => {
    const callback = scheduledFrames.get(frameId);
    scheduledFrames.delete(frameId);
    callback();
  });
  scheduledFrames.get(staleRenderFrameId)?.();
  scheduledFrames.get(staleMeasureFrameId)?.();

  assert.equal(
    scrollEl.scrollTop,
    0,
    'a non-preserved search render must defeat browser scroll anchoring and remain at the first result',
  );
  assert.deepEqual(context.canceledBrowserAnimationFrames, [staleRenderFrameId, staleMeasureFrameId]);
  assert.equal(scheduledFrames.has(staleRenderFrameId), false);
  assert.equal(scheduledFrames.has(staleMeasureFrameId), false);
  assert.ok(context.clearedBrowserTimeouts.includes(43));
  assert.equal(restoredMeasuredAnchor, false);
  assert.equal(virtualGrid._resetScrollAfterMeasure, false);

  scrollEl.scrollTop = 320;
  virtualGrid.stabilizeScrollAfterMeasurement({ scrollTop: 320 });
  const preservedFrameId = [...scheduledFrames.keys()].at(-1);
  const preservedFrame = scheduledFrames.get(preservedFrameId);
  scheduledFrames.delete(preservedFrameId);
  preservedFrame();
  assert.equal(restoredMeasuredAnchor, true);
  assert.equal(scrollEl.scrollTop, 842, 'preserved renders must retain measured anchor restoration');
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 600;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
  };
  let restoreCount = 0;
  virtualGrid.restoreScrollAnchor = () => {
    restoreCount += 1;
    scrollEl.scrollTop -= 130;
  };
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 6320;
  virtualGrid.stabilizeScrollAfterMeasurement({ scrollTop: 6336 });
  const stabilizeFrameId = virtualGrid._stabilizeRaf;
  const stabilizeFrame = scheduledFrames.get(stabilizeFrameId);
  assert.equal(scrollEl.scrollTop, 6190);
  assert.equal(restoreCount, 1);

  virtualGrid.scheduleMeasureRows(true);
  const measureFrameId = virtualGrid._measureRaf;
  scrollEl.dispatchEvent({ type: 'scroll' });
  assert.equal(
    virtualGrid._measureRaf,
    measureFrameId,
    'an owned restoration scroll must retain the measurement that reconciles its layout',
  );
  assert.equal(context.canceledBrowserAnimationFrames.includes(measureFrameId), false);
  stabilizeFrame();

  assert.equal(
    restoreCount,
    1,
    'the next-frame stabilization must not apply the relative anchor delta twice',
  );
  assert.equal(scrollEl.scrollTop, 6190);
  assert.equal(
    context.canceledBrowserAnimationFrames.includes(stabilizeFrameId),
    false,
    'a matching programmatic anchor-restore event must not cancel its own stabilization frame',
  );

  scrollEl.dispatchEvent({ type: 'wheel' });
  assert.equal(virtualGrid._measureRaf, null);
  assert.ok(
    context.canceledBrowserAnimationFrames.includes(measureFrameId),
    'real wheel intent must still cancel measurement even before the scroll coordinate changes',
  );
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 700;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
  };
  virtualGrid.restoreScrollAnchor = (anchor) => {
    scrollEl.scrollTop = Number(anchor?.scrollTop || 0);
  };
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 6336;
  virtualGrid.stabilizeScrollAfterMeasurement({ scrollTop: 6336 });
  const staleStabilizeFrameId = virtualGrid._stabilizeRaf;
  const staleStabilizeFrame = scheduledFrames.get(staleStabilizeFrameId);
  assert.equal(typeof staleStabilizeFrame, 'function');

  scrollEl.scrollTop = 6888;
  scrollEl.dispatchEvent({ type: 'scroll' });
  staleStabilizeFrame();

  assert.equal(
    scrollEl.scrollTop,
    6888,
    'a delayed measurement anchor must not undo a newer user scroll',
  );
  assert.ok(
    context.canceledBrowserAnimationFrames.includes(staleStabilizeFrameId),
    'a newer scroll should cancel the pending measurement stabilization frame',
  );
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 800;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
    scheduledFrames.delete(frameId);
  };
  virtualGrid.restoreScrollAnchor = () => {
    scrollEl.scrollTop = 1694;
  };
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 1694;
  assert.equal(
    virtualGrid.restoreOwnedAbsoluteScrollPosition({ scrollLeft: 0, scrollTop: 1147 }),
    true,
  );
  assert.equal(scrollEl.scrollTop, 1147);
  const terminalRestoreFrame = scheduledFrames.get(virtualGrid._scrollRestoreRaf);
  assert.equal(typeof terminalRestoreFrame, 'function');
  scrollEl.scrollTop = 1129;
  virtualGrid.onScroll();
  terminalRestoreFrame();
  assert.equal(
    scrollEl.scrollTop,
    1147,
    'a terminal mutation owner must correct a same-frame browser scroll-anchor adjustment',
  );
  scrollEl.scrollTop = 1129;
  virtualGrid.onScroll();
  assert.equal(
    scrollEl.scrollTop,
    1147,
    'a terminal mutation owner must correct a browser scroll-anchor adjustment after its scheduled frame',
  );
  virtualGrid.stabilizeScrollAfterMeasurement({ scrollTop: 1694 });
  const stabilizationFrame = scheduledFrames.get(virtualGrid._stabilizeRaf);
  assert.equal(typeof stabilizationFrame, 'function');
  stabilizationFrame();

  assert.equal(
    scrollEl.scrollTop,
    1147,
    'a terminal mutation owner must survive delayed virtual-grid measurement reconciliation',
  );
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 900;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };

  scrollEl.scrollTop = 7149;
  virtualGrid.onScroll();

  const renderFrameId = virtualGrid._raf;
  const renderFrame = scheduledFrames.get(renderFrameId);
  assert.equal(typeof renderFrame, 'function');
  const diagnostics = context.__ALBUM_HAVEN_VIRTUAL_GRID__;
  assert.equal(
    diagnostics.events.length,
    1,
    'one pending render RAF cycle must allocate only one scroll-history record',
  );
  for (let index = 0; index < 20; index += 1) {
    scrollEl.scrollTop = 7150 + index;
    virtualGrid.onScroll();
  }
  assert.equal(
    diagnostics.events.length,
    1,
    'coalesced raw scroll events must update latest state without allocating event-history records',
  );
  assert.equal(diagnostics.latestScroll.scrollTop, 7169);
  renderFrame();

  assert.ok(diagnostics, 'the production virtual grid should expose bounded read-only diagnostics');
  assert.ok(diagnostics.events.length <= diagnostics.maxEvents);
  assert.ok(diagnostics.events.some((event) => event.type === 'scroll-event'));
  assert.ok(diagnostics.events.some((event) => event.type === 'render-completed'));
  assert.ok(
    diagnostics.events.every((event) => Number.isFinite(event.epoch)),
    'every diagnostic event must retain its creation time',
  );
  assert.equal(diagnostics.latestScroll.scrollTop, 7169);
  assert.equal(diagnostics.latestRender.viewportTop, 7169);
  assert.equal(diagnostics.latestRender.viewportBottom, 7809);
  assert.equal(diagnostics.latestRender.renderGeneration, virtualGrid._renderGeneration);
  assert.equal(diagnostics.latestRender.renderRafOwner, renderFrameId);
  assert.equal(diagnostics.latestRender.topSpacerHeight, 0);
  assert.equal(diagnostics.latestRender.bottomSpacerHeight, 0);

  for (let index = 0; index < diagnostics.maxEvents + 5; index += 1) {
    virtualGrid.recordDiagnosticEvent('bounded-probe', { index });
  }
  assert.equal(diagnostics.events.length, diagnostics.maxEvents);
  assert.equal(diagnostics.events.at(-1).index, diagnostics.maxEvents + 4);

  // A deferral recorded before a busy burst stays readable after the bounded list turns over.
  const deferred = virtualGrid.recordDiagnosticEvent('group-update-deferred', { reason: 'probe' });
  for (let index = 0; index < diagnostics.maxEvents; index += 1) {
    virtualGrid.recordDiagnosticEvent('scroll-event');
  }
  assert.ok(!diagnostics.events.some((event) => event.type === 'group-update-deferred'));
  assert.equal(diagnostics.lastByType['group-update-deferred'].sequence, deferred.sequence);
  assert.equal(diagnostics.lastByType['scroll-event'].sequence, diagnostics.events.at(-1).sequence);
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 950;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
  };

  scrollEl.scrollTop = 547;
  virtualGrid.onScroll();
  const pendingScrollFrameId = virtualGrid._raf;

  virtualGrid.setGroups(
    [{ artist: 'Hydrated Artist', artist_display: 'Hydrated Artist', albums: [] }],
    [],
    null,
    {
      absoluteScrollPosition: { scrollLeft: 0, scrollTop: 547 },
      preserveAbsoluteScroll: true,
      preserveScroll: true,
    },
  );

  const diagnostics = context.__ALBUM_HAVEN_VIRTUAL_GRID__;
  assert.ok(context.canceledBrowserAnimationFrames.includes(pendingScrollFrameId));
  assert.equal(diagnostics.latestScroll.scrollTop, 547);
  assert.equal(diagnostics.latestScroll.renderGeneration, virtualGrid._renderGeneration);
  assert.equal(diagnostics.latestScroll.renderRafOwner, pendingScrollFrameId);
  assert.equal(diagnostics.latestRender.viewportTop, 547);
  assert.equal(diagnostics.latestRender.renderGeneration, virtualGrid._renderGeneration);
  assert.equal(diagnostics.latestRender.renderRafOwner, pendingScrollFrameId);
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = new Map();
  let nextFrameId = 100;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.set(nextFrameId, callback);
    return nextFrameId;
  };
  context.cancelBrowserAnimationFrame = (frameId) => {
    context.canceledBrowserAnimationFrames.push(frameId);
  };
  virtualGrid.render = () => {};
  let primeCount = 0;
  virtualGrid.primeVisibleCoverImages = () => {
    primeCount += 1;
  };
  const firstGroups = [{ artist: 'First', artist_display: 'First', albums: [] }];
  const secondGroups = [{ artist: 'Second', artist_display: 'Second', albums: [] }];

  virtualGrid.setGroups(firstGroups, [], null, {});
  const firstGenerationFrameId = virtualGrid._scrollRestoreRaf;
  virtualGrid.setGroups(secondGroups, [], null, {});
  const secondGenerationFrameId = virtualGrid._scrollRestoreRaf;
  scrollEl.scrollTop = 777;

  scheduledFrames.get(firstGenerationFrameId)();
  assert.equal(scrollEl.scrollTop, 777, 'a stale setGroups frame must not reset the current generation scroll');
  assert.equal(primeCount, 2, 'a stale setGroups frame must not prime covers in the current generation');
  assert.ok(context.canceledBrowserAnimationFrames.includes(firstGenerationFrameId));

  scheduledFrames.get(secondGenerationFrameId)();
  assert.equal(scrollEl.scrollTop, 0);
  assert.equal(primeCount, 3, 'only the current generation frame may prime visible covers');
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Family Relative';
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  scrollEl.scrollTop = 842;

  virtualGrid.setGroups(
    [{ artist: 'Family Relative', artist_display: 'Family Relative', albums: [] }],
    [],
    null,
    {
      preserveScroll: true,
      resetScrollForUserArtistSelection: true,
    },
  );

  assert.equal(
    scrollEl.scrollTop,
    0,
    'an explicit user artist selection must override anchor preservation and show the new primary heading',
  );
  assert.equal(virtualGrid._resetScrollAfterMeasure, true);
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const events = [];
  const scheduledFrames = [];
  let nextFrameId = 0;
  context.scheduleBrowserAnimationFrame = (callback) => {
    nextFrameId += 1;
    scheduledFrames.push({ callback, id: nextFrameId });
    return nextFrameId;
  };
  virtualGrid.scheduleMeasureRows = () => {};
  const groups = [
    {
      artist: 'Root Artist',
      artist_display: 'Root Artist',
      albums: Array.from({ length: 4 }, (_value, index) => ({
        key: `root-${index + 1}`,
        name: `Root Album ${index + 1}`,
        album_artist: 'Root Artist',
        album_rating: 8,
        hasCover: true,
        tracks: [],
      })),
    },
  ];

  virtualGrid.setGroups(groups, [], null, {});
  assert.deepEqual(context.queuedTrackModalAlbumDetailPrewarms, []);
  assert.deepEqual(context.visibleTrackModalAlbumDetailPrewarmCalls, []);
  scheduledFrames.splice(0).forEach(({ callback }) => callback());
  assert.deepEqual(
    context.visibleTrackModalAlbumDetailPrewarmCalls,
    [],
    'visible-detail scanning must wait through the immediate post-render frame',
  );
  scheduledFrames.splice(0).forEach(({ callback }) => callback());
  assert.deepEqual(
    context.visibleTrackModalAlbumDetailPrewarmCalls,
    [],
    'automatic detail requests must not compete with immediate follow-up navigation',
  );
  const firstDeferredPrewarm = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(firstDeferredPrewarm.delay, 250);

  virtualGrid.setGroups(groups, [], null, {});
  scheduledFrames.splice(0).forEach(({ callback }) => callback());
  scheduledFrames.splice(0).forEach(({ callback }) => callback());
  const currentDeferredPrewarm = context.__scheduledBrowserTimeouts.at(-1);
  assert.notEqual(currentDeferredPrewarm.id, firstDeferredPrewarm.id);
  assert.ok(
    context.clearedBrowserTimeouts.includes(firstDeferredPrewarm.id),
    'a replacement render must cancel stale speculative detail work',
  );
  firstDeferredPrewarm.callback();
  assert.deepEqual(context.visibleTrackModalAlbumDetailPrewarmCalls, []);
  currentDeferredPrewarm.callback();
  assert.deepEqual(context.visibleTrackModalAlbumDetailPrewarmCalls, [{
    container: virtualGrid.containerEl,
    scroll: virtualGrid.scrollEl,
    limit: undefined,
  }], 'a settled render should prewarm only after navigation stays quiescent');

  context.queueTrackModalAlbumDetailsPrewarm = (albumKey) => {
    events.push(`prewarm:${albumKey}`);
    context.queuedTrackModalAlbumDetailPrewarms.push(albumKey);
  };
  context.state.view.selected_artist = 'Root Artist';
  virtualGrid.setGroups(groups, [], null, {});
  scheduledFrames.splice(0).forEach(({ callback }) => callback());
  scheduledFrames.splice(0).forEach(({ callback }) => callback());
  assert.deepEqual(context.queuedTrackModalAlbumDetailPrewarms, []);
  assert.equal(context.queuedVisibleTrackModalAlbumDetailPrewarms, 1);
  assert.deepEqual(events, [], 'rendering must not speculate album-detail requests without user intent');

  assert.equal(
    context.__scheduledBrowserTimeouts.some((entry) => entry.delay === 2000 || entry.delay === 700),
    false,
    'gallery covers must not use the retired delayed serial loader',
  );
}

test('a scroll that settles on an unchanged rendered range still prefetches the visible cards', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const frames = [];
  context.scheduleBrowserAnimationFrame = (callback) => { frames.push(callback); return frames.length; };
  virtualGrid.scheduleMeasureRows = () => {};
  const runFrames = () => { frames.splice(0).forEach((callback) => callback()); };
  const lastTimeout = (delay) => context.__scheduledBrowserTimeouts.filter((entry) => entry.delay === delay).at(-1);
  virtualGrid.setGroups([{
    artist: 'Root Artist',
    artist_display: 'Root Artist',
    albums: Array.from({ length: 4 }, (_value, index) => ({
      key: `root-${index + 1}`, name: `Root Album ${index + 1}`, album_artist: 'Root Artist', hasCover: true, tracks: [],
    })),
  }], [], null, {});
  runFrames();
  runFrames();
  lastTimeout(250).callback();
  assert.equal(context.visibleTrackModalAlbumDetailPrewarmCalls.length, 1);

  // The user scrolls; the rendered range does not change, so no render reschedules the prefetch.
  const firstPrefetchTimer = lastTimeout(250);
  virtualGrid.onScroll();
  runFrames();
  assert.equal(virtualGrid.isScrollSettled, false);
  lastTimeout(96).callback();
  runFrames();
  runFrames();
  assert.notEqual(lastTimeout(250), firstPrefetchTimer, 'settling must schedule a fresh prefetch');
  lastTimeout(250).callback();

  assert.equal(context.visibleTrackModalAlbumDetailPrewarmCalls.length, 2,
    'the cards the user stopped on must be prefetched once scrolling settles');
});

/* Automatic render-time album-detail prewarming was intentionally removed.
{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const section = {
    kind: 'artist',
    top: 0,
    bottom: 600,
    blocksData: [{
      kind: 'row',
      albums: [{ key: 'selected-1' }, { key: 'selected-2' }],
    }],
    blockOffsets: [0],
    blockHeights: [600],
  };
  context.state.view.selected_artist = 'Neal Morse';
  context.galleryCoverLoadScheduler.diagnostics.active = 1;
  context.galleryCoverLoadScheduler.diagnostics.queuedNear = 1;
  virtualGrid.lastKey = 'range:selected';

  virtualGrid.prewarmVisibleAlbumDetails([section], 0, 600, 2, 'range:selected');
  const pendingCoverCallback = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(pendingCoverCallback.delay, 16);
  assert.deepEqual(
    context.queuedTrackModalAlbumDetailPrewarms,
    [],
    'selected-artist detail prewarming must not compete with the first visible cover',
  );
  pendingCoverCallback.callback();
  const readinessCallback = context.__scheduledBrowserTimeouts.at(-1);
  assert.notEqual(readinessCallback.id, pendingCoverCallback.id);
  assert.deepEqual(context.queuedTrackModalAlbumDetailPrewarms, []);

  readinessCallback.callback();
  assert.deepEqual(
    context.queuedTrackModalAlbumDetailPrewarms,
    [],
    'one decoded cover must not release detail requests while other foreground covers remain',
  );

  context.galleryCoverLoadScheduler.diagnostics.active = 0;
  context.galleryCoverLoadScheduler.diagnostics.queuedNear = 0;
  const foregroundIdleCallback = context.__scheduledBrowserTimeouts.at(-1);
  foregroundIdleCallback.callback();
  assert.deepEqual(
    context.queuedTrackModalAlbumDetailPrewarms,
    ['selected-1', 'selected-2'],
    'full foreground-cover idle should release selected-artist detail prewarming',
  );
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const section = {
    kind: 'artist',
    top: 0,
    bottom: 600,
    blocksData: [{
      kind: 'row',
      albums: Array.from({ length: 4 }, (_value, index) => ({ key: `root-${index + 1}` })),
    }],
    blockOffsets: [0],
    blockHeights: [600],
  };
  context.__albumTitleButtons = [
    context.createAlbumTitleButton('root-1', {
      top: 20, right: 220, bottom: 60, left: 20, width: 200, height: 40,
    }),
    context.createAlbumTitleButton('root-3', {
      top: 180, right: 700, bottom: 220, left: 500, width: 200, height: 40,
    }),
    context.createAlbumTitleButton('root-2', {
      top: 180, right: 460, bottom: 220, left: 260, width: 200, height: 40,
    }),
    context.createAlbumTitleButton('root-4', {
      top: 260, right: 220, bottom: 300, left: 20, width: 200, height: 40,
    }),
  ];
  scrollEl.getBoundingClientRect = () => ({
    top: 100, right: 980, bottom: 740, left: 0, width: 980, height: 640,
  });
  virtualGrid.lastKey = 'range:first';

  virtualGrid.prewarmVisibleAlbumDetails([section], 0, 600, 2, 'range:first');
  const firstCallback = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(firstCallback.delay, 200);
  assert.deepEqual(context.queuedTrackModalAlbumDetailPrewarms, [], 'root prewarming should be debounced');

  virtualGrid.lastKey = 'range:second';
  scrollEl.scrollTop = 20;
  virtualGrid.prewarmVisibleAlbumDetails([section], 20, 620, 2, 'range:second');
  const secondCallback = context.__scheduledBrowserTimeouts.at(-1);
  assert.notEqual(secondCallback.id, firstCallback.id);
  assert.ok(context.clearedBrowserTimeouts.includes(firstCallback.id), 'a new range should cancel stale work');

  firstCallback.callback();
  assert.deepEqual(context.queuedTrackModalAlbumDetailPrewarms, []);
  secondCallback.callback();
  assert.deepEqual(
    context.queuedTrackModalAlbumDetailPrewarms,
    ['root-3', 'root-2'],
    'root prewarming should use the first two intersecting rendered title buttons in DOM order',
  );
}

{
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const events = [];
  const section = {
    kind: 'artist',
    top: 0,
    bottom: 600,
    blocksData: [{
      kind: 'row',
      albums: [{ key: 'root-1' }, { key: 'root-2' }, { key: 'root-3' }],
    }],
    blockOffsets: [0],
    blockHeights: [600],
  };
  context.__albumTitleButtons = [
    context.createAlbumTitleButton('root-1', {
      top: 140, right: 220, bottom: 180, left: 20, width: 200, height: 40,
    }),
    context.createAlbumTitleButton('root-2', {
      top: 140, right: 460, bottom: 180, left: 260, width: 200, height: 40,
    }),
    context.createAlbumTitleButton('root-3', {
      top: 140, right: 700, bottom: 180, left: 500, width: 200, height: 40,
    }),
  ];
  scrollEl.getBoundingClientRect = () => ({
    top: 100, right: 980, bottom: 740, left: 0, width: 980, height: 640,
  });
  context.queueTrackModalAlbumDetailsPrewarm = (albumKey) => events.push(`prewarm:${albumKey}`);
  virtualGrid.lastKey = 'range:stable';

  virtualGrid.prewarmVisibleAlbumDetails([section], 0, 600, 2, 'range:stable');
  const staleDuplicate = context.__scheduledBrowserTimeouts.at(-1);
  virtualGrid.prewarmVisibleAlbumDetails([section], 0, 600, 2, 'range:stable');
  const currentCallback = context.__scheduledBrowserTimeouts.at(-1);
  staleDuplicate.callback();
  currentCallback.callback();
  assert.deepEqual(events, [
    'prewarm:root-1',
    'prewarm:root-2',
  ], 'repeated renders should keep one current detail-prewarm batch');
}
*/

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.artist_groups = [
    {
      artist: 'Neal Morse',
      artist_display: 'Neal Morse',
      albums: [
        {
          key: 'neal morse::one',
          pathSignature: 'X:\\SyntheticMusic\\Synthetic Artist\\One\\01 - Creation.mp3',
          name: 'One',
          album_artist: 'Neal Morse',
          album_rating: 10,
          tracks: [{ path: 'X:\\SyntheticMusic\\Synthetic Artist\\One\\01 - Creation.mp3', duration_seconds: 120 }],
          total_duration_seconds: 120,
        },
      ],
    },
  ];

  virtualGrid.setGroups([], [], null, {});

  assert.match(
    containerEl.innerHTML,
    /data-album-key="neal morse::one"/,
    'live album cards must keep the stable album key on tracklist triggers',
  );
  assert.equal(context.getIndexedAlbum('neal morse::one')?.name, 'One');
  assert.equal(
    context.getIndexedAlbum('X:\\SyntheticMusic\\Synthetic Artist\\One\\01 - Creation.mp3')?.name,
    'One',
  );
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const section = {
    sectionKey: 'artist:test',
    blockHeights: [420],
    blockMeasureKeys: ['row:3:alpha|beta|gamma'],
    measuredBlockKeys: ['row:3:alpha|beta|gamma'],
  };
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  const measuredRow = createMeasuredRow(section.sectionKey, 0, {
    cardHeights: [301, 318, 292],
    rowHeight: 318,
  });
  context.__rows = [measuredRow];
  virtualGrid.measureRenderedRows();
  assert.equal(measuredRow.cardMeasureCalls, 0);
  assert.equal(measuredRow.rowMeasureCalls, 0);
  assert.equal(section.blockHeights[0], 420);
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const section = {
    sectionKey: 'artist:test',
    blockHeights: [420],
    blockMeasureKeys: ['row:3:alpha|beta|gamma'],
    measuredBlockKeys: [''],
  };
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  const measuredRow = createMeasuredRow(section.sectionKey, 0, {
    cardHeights: [301, 318, 292],
    rowHeight: 318,
  });
  context.__rows = [measuredRow];
  virtualGrid.measureRenderedRows();
  assert.equal(measuredRow.cardMeasureCalls, 0);
  assert.equal(measuredRow.rowMeasureCalls, 1);
  assert.equal(section.blockHeights[0], 318);
  assert.equal(section.measuredBlockKeys[0], 'row:3:alpha|beta|gamma');
}

test('row height reconciliation preserves browser layout-unit precision', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const section = {
    sectionKey: 'artist:fractional-row',
    blockHeights: [319],
    blockMeasureKeys: ['row:3:alpha|beta|gamma'],
    measuredBlockKeys: [''],
  };
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  context.__rows = [createMeasuredRow(section.sectionKey, 0, { rowHeight: 318.625 })];
  context.__rowSelectorQueryCount = 1;
  virtualGrid.captureScrollAnchor = () => null;
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.stabilizeScrollAfterMeasurement = () => {};

  virtualGrid.measureRenderedRows();

  assert.equal(section.blockHeights[0], 318.625);
});

test('row height reconciliation ignores collapsed measurements while the gallery is hidden', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const section = {
    sectionKey: 'artist:hidden-row',
    blockHeights: [111],
    blockMeasureKeys: ['row:1:hidden-album'],
    measuredBlockKeys: [''],
  };
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  context.__rows = [createMeasuredRow(section.sectionKey, 0, { rowHeight: 2 })];
  context.__rowSelectorQueryCount = 1;
  scrollEl.getBoundingClientRect = () => ({ width: 0, height: 0 });
  virtualGrid.captureScrollAnchor = () => null;
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.stabilizeScrollAfterMeasurement = () => {};

  virtualGrid.measureRenderedRows();

  assert.equal(section.blockHeights[0], 111);
  assert.equal(
    section.measuredBlockKeys[0],
    '',
    'a hidden row must remain eligible for measurement when the gallery becomes visible',
  );
});

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const first = { key: 'artist:alpha', html: '<section class="artist-section alpha">Alpha</section>' };
  const second = { key: 'artist:beta', html: '<section class="artist-section beta">Beta</section>' };
  virtualGrid.patchRenderedSections([first, second]);
  const alphaNode = containerEl.children[0];
  const betaNode = containerEl.children[1];
  assert.equal(containerEl.children.length, 2);
  assert.equal(alphaNode.dataset.virtualSectionKey, 'artist:alpha');
  assert.equal(betaNode.dataset.virtualSectionKey, 'artist:beta');

  const secondUpdated = { key: 'artist:beta', html: '<section class="artist-section beta">Beta Updated</section>' };
  virtualGrid.patchRenderedSections([first, secondUpdated]);
  assert.equal(containerEl.children.length, 2);
  assert.equal(containerEl.children[0], alphaNode);
  assert.notEqual(containerEl.children[1], betaNode);
  assert.equal(containerEl.children[1].innerHTML, 'Beta Updated');
}

test('replacing a keyed artist section never transiently mounts both versions', () => {
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const original = {
    key: 'artist:merge-target',
    html: '<section class="artist-section">Original album card</section>',
  };
  virtualGrid.patchRenderedSections([original]);

  const mountedKeyCounts = [];
  const originalAppendChild = containerEl.appendChild;
  const originalRemoveChild = containerEl.removeChild;
  const recordMountedKeyCount = () => {
    mountedKeyCounts.push(containerEl.children.filter(
      (child) => child.dataset.virtualSectionKey === original.key,
    ).length);
  };
  containerEl.appendChild = function appendChildAndRecord(child) {
    const result = originalAppendChild.call(this, child);
    recordMountedKeyCount();
    return result;
  };
  containerEl.removeChild = function removeChildAndRecord(child) {
    const result = originalRemoveChild.call(this, child);
    recordMountedKeyCount();
    return result;
  };

  virtualGrid.patchRenderedSections([{
    ...original,
    html: '<section class="artist-section">Merged album card</section>',
  }]);

  assert.equal(
    Math.max(...mountedKeyCounts),
    1,
    'a section replacement must remove the obsolete keyed section before mounting its replacement',
  );
});

test('canonical same-artist reconciliation retains mounted cards without an optimistic preservation hint', () => {
  const {
    context,
    containerEl,
    scrollEl,
  } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const albumCardSelector = '.album-card[data-gallery-card-key]';

  const makeCard = (key, renderKey, content = renderKey) => {
    const attributeValues = new Map([
      ['data-gallery-card-key', key],
      ['data-gallery-card-render-key', renderKey],
    ]);
    return {
      key,
      parentNode: null,
      childNodes: [content],
      get attributes() {
        return Array.from(attributeValues, ([name, value]) => ({ name, value }));
      },
      getAttribute(name) {
        return attributeValues.get(name) || '';
      },
      setAttribute(name, value) {
        attributeValues.set(name, String(value));
      },
      removeAttribute(name) {
        attributeValues.delete(name);
      },
      replaceChildren(...children) {
        this.childNodes = [...children];
      },
      querySelector() {
        return null;
      },
      replaceWith(replacement) {
        const parent = this.parentNode;
        const index = parent?.cards.indexOf(this) ?? -1;
        if (!parent || index < 0) return;
        const previousParent = replacement.parentNode;
        if (previousParent && previousParent !== parent) {
          const previousIndex = previousParent.cards.indexOf(replacement);
          if (previousIndex >= 0) previousParent.cards.splice(previousIndex, 1);
        }
        parent.cards[index] = replacement;
        parent.childNodes = [...parent.cards];
        replacement.parentNode = parent;
        this.parentNode = null;
      },
    };
  };
  const makeSection = (key, version, cards) => {
    const section = {
      cards: [...cards],
      childNodes: [...cards],
      dataset: { virtualSectionKey: key },
      innerHTML: version,
      parentNode: null,
      tagName: 'section',
      getAttribute(name) {
        return name === 'data-virtual-section-key' ? key : '';
      },
      isEqualNode(other) {
        return this.innerHTML === other?.innerHTML;
      },
      querySelectorAll(selector) {
        return selector === albumCardSelector ? this.cards : [];
      },
      replaceChildren(...children) {
        this.cards = [...children];
        this.childNodes = [...children];
        this.cards.forEach((card) => {
          card.parentNode = this;
        });
      },
      remove() {
        this.parentNode?.removeChild(this);
      },
    };
    section.cards.forEach((card) => {
      card.parentNode = section;
    });
    return section;
  };

  const originalContainerQuerySelectorAll = containerEl.querySelectorAll.bind(containerEl);
  containerEl.querySelectorAll = (selector) => (
    selector === albumCardSelector
      ? containerEl.children.flatMap((section) => section.cards || [])
      : originalContainerQuerySelectorAll(selector)
  );
  virtualGrid.createRenderedSectionNode = (record) => record.node;

  const editedOld = makeCard('album-a', 'render-a-old', 'old canonical content');
  const scrollAnchor = makeCard('album-b', 'render-b-stable');
  const removed = makeCard('album-c', 'render-c');
  const initialSection = makeSection(
    'artist:same',
    'initial',
    [editedOld, scrollAnchor, removed],
  );
  scrollEl.scrollTop = 420;

  virtualGrid.patchRenderedSections([{
    key: 'artist:same',
    html: 'initial',
    node: initialSection,
  }]);

  const editedNew = makeCard('album-a', 'render-a-new', 'new canonical content');
  const anchorTemplate = makeCard('album-b', 'render-b-stable');
  const inserted = makeCard('album-d', 'render-d');
  const canonicalSection = makeSection(
    'artist:same',
    'canonical',
    [editedNew, anchorTemplate, inserted],
  );

  virtualGrid.patchRenderedSections([{
    key: 'artist:same',
    html: 'canonical',
    node: canonicalSection,
  }]);

  const finalCards = containerEl.children[0].cards;
  assert.deepEqual(
    finalCards.map((card) => card.key),
    ['album-a', 'album-b', 'album-d'],
  );
  assert.strictEqual(
    finalCards[0],
    editedOld,
    'a canonical render-key change must patch the stable album card Element in place',
  );
  assert.equal(finalCards[0].getAttribute('data-gallery-card-render-key'), 'render-a-new');
  assert.deepEqual(finalCards[0].childNodes, ['new canonical content']);
  assert.notStrictEqual(finalCards[0], editedNew);
  assert.equal(finalCards.includes(removed), false);
  assert.strictEqual(finalCards[2], inserted);
  assert.strictEqual(
    finalCards[1],
    scrollAnchor,
    'the unrelated undecoded card Element must remain the mounted scroll anchor',
  );
  assert.notStrictEqual(finalCards[1], anchorTemplate);
  assert.equal(scrollEl.scrollTop, 420);
});

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const originalPrimary = {
    key: 'artist:lead',
    html: '<section class="artist-section lead">Lead</section>',
  };
  const originalPartner = {
    key: 'family:partner',
    html: '<section class="artist-section partner">Partner</section>',
  };
  virtualGrid.patchRenderedSections([originalPrimary, originalPartner]);
  const primaryNode = containerEl.children[0];
  const partnerNode = containerEl.children[1];

  const promotedPartner = {
    key: 'artist:partner',
    html: '<section class="artist-section partner primary">Partner Primary</section>',
  };
  const demotedLead = {
    key: 'family:lead',
    html: '<section class="artist-section lead family">Lead Family</section>',
  };
  virtualGrid.patchRenderedSections([promotedPartner, demotedLead], {
    preserveExistingChildren: true,
  });

  assert.equal(containerEl.children.length, 2);
  assert.equal(containerEl.children[0], primaryNode);
  assert.equal(containerEl.children[1], partnerNode);
  assert.equal(primaryNode.dataset.virtualSectionKey, 'artist:partner');
  assert.equal(primaryNode.innerHTML, 'Partner Primary');
  assert.doesNotMatch(primaryNode.innerHTML, /<section\b/i);
  assert.equal(partnerNode.dataset.virtualSectionKey, 'family:lead');
  assert.equal(partnerNode.innerHTML, 'Lead Family');
  assert.doesNotMatch(partnerNode.innerHTML, /<section\b/i);

  virtualGrid._renderGeneration = 12;
  virtualGrid._preserveExistingChildrenGeneration = 12;
  const measuredPartner = {
    ...promotedPartner,
    html: '<section class="artist-section partner primary">Partner Primary Measured</section>',
  };
  virtualGrid.patchRenderedSections([measuredPartner, demotedLead]);

  assert.equal(
    containerEl.children[0],
    primaryNode,
    'a later measurement render in the preserved generation must keep the mounted section',
  );
  assert.equal(primaryNode.innerHTML, 'Partner Primary Measured');

  virtualGrid._renderGeneration = 13;
  const ordinaryPartner = {
    ...measuredPartner,
    html: '<section class="artist-section partner primary">Ordinary Replacement</section>',
  };
  virtualGrid.patchRenderedSections([ordinaryPartner, demotedLead]);
  assert.notEqual(
    containerEl.children[0],
    primaryNode,
    'the preservation contract must not leak into a later render generation',
  );
}

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const album = (artist, name, index) => ({
    album_artist: artist,
    key: `${artist}-${index}`,
    name,
    year: 1990 + index,
    tracks: [],
  });
  const partnerAlbums = Array.from(
    { length: 10 },
    (_value, index) => album('Control Signal Partner', `Partner ${index + 1}`, index),
  );
  const leadAlbums = Array.from(
    { length: 10 },
    (_value, index) => album(
      'Control Signal Lead',
      index === 9 ? 'Control Lead Solo' : `Lead ${index + 1}`,
      index,
    ),
  );
  const ownerAlbums = [album(
    'Control Signal Lead / Control Signal Partner',
    'Non-Compilation Cross-Credits',
    0,
  )];

  context.state.view.selected_artist = 'Control Signal Partner';
  virtualGrid.setGroups(
    [{
      artist: 'Control Signal Partner',
      artist_display: 'Control Signal Partner',
      albums: partnerAlbums,
    }],
    [{
      artist: 'Control Signal Lead',
      artist_display: 'Control Signal Lead',
      albums: leadAlbums,
    }, {
      artist: 'Control Signal Lead / Control Signal Partner',
      artist_display: 'Control Signal Lead / Control Signal Partner',
      albums: ownerAlbums,
    }],
    null,
    {},
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  const initialChildren = [...containerEl.children];
  const initialPartnerSection = initialChildren.find((node) => (
    node.innerHTML.includes('<h2 class="artist-name">Control Signal Partner</h2>')
  ));
  assert.ok(initialPartnerSection, 'the selected primary family member must be attached');
  assert.match(
    initialPartnerSection.innerHTML,
    /class="[^"]*album-title-button[^"]*"[^>]*><span data-gallery-metadata-text>Partner 1<\/span><\/button>/,
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(
      virtualGrid.sections
        .filter((section) => section.kind === 'artist')
        .map((section) => section.group.artist),
    )),
    [
      'Control Signal Partner',
      'Control Signal Lead',
      'Control Signal Lead / Control Signal Partner',
    ],
    'local promotion keeps complete family data even when offscreen sections are not mounted',
  );
  assert.doesNotMatch(
    containerEl.innerHTML,
    /Control Lead Solo/,
    'offscreen family albums must remain virtualized',
  );

  context.state.view.selected_artist = 'Control Signal Lead';
  virtualGrid.setGroups(
    [{
      artist: 'Control Signal Lead',
      artist_display: 'Control Signal Lead',
      albums: leadAlbums,
    }],
    [{
      artist: 'Control Signal Partner',
      artist_display: 'Control Signal Partner',
      albums: partnerAlbums,
    }, {
      artist: 'Control Signal Lead / Control Signal Partner',
      artist_display: 'Control Signal Lead / Control Signal Partner',
      albums: ownerAlbums,
    }],
    null,
    {
      preserveMountedGalleryChildren: true,
    },
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  assert.equal(containerEl.children.length, initialChildren.length);
  containerEl.children.forEach((child, index) => {
    assert.equal(child, initialChildren[index]);
  });
  const promotedLeadSection = containerEl.children.find((node) => (
    node.innerHTML.includes('<h2 class="artist-name">Control Signal Lead</h2>')
  ));
  assert.ok(promotedLeadSection);
  assert.match(
    promotedLeadSection.innerHTML,
    /class="[^"]*album-title-button[^"]*"[^>]*><span data-gallery-metadata-text>Lead 1<\/span><\/button>/,
  );
  const retainedLead = virtualGrid.sections.find((section) => (
    section.kind === 'artist'
    && section.group.artist === 'Control Signal Lead'
  ));
  assert.equal(retainedLead.group.albums.at(-1).name, 'Control Lead Solo');
  const retainedPartner = virtualGrid.sections.find((section) => (
    section.kind === 'artist'
    && section.group.artist === 'Control Signal Partner'
  ));
  assert.ok(retainedPartner);
  assert.equal(
    retainedPartner.group.albums.at(-1).name,
    'Partner 10',
    'the demoted offscreen member remains available for virtualized scrolling',
  );
}

{
  const { context, containerEl, topSpacerEl, bottomSpacerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.primary_artist_groups = [
    {
      artist: 'Rendered Artist',
      artist_display: 'Rendered Artist',
      albums: [
        {
          key: 'rendered-1',
          name: 'Rendered Album',
          album_artist: 'Rendered Artist',
          album_rating: 8,
          tracks: [{ duration_seconds: 180 }],
          total_duration_seconds: 180,
        },
      ],
    },
  ];
  virtualGrid.setGroups = () => {
    containerEl.children = [];
    containerEl.innerHTML = '';
  };
  context.renderArtistGroups();
  assert.match(containerEl.innerHTML, /Rendered Artist[\s\S]*1 album/);
  assert.match(containerEl.innerHTML, /Rendered Album/);
  assert.equal(topSpacerEl.style.height, '0px');
  assert.equal(bottomSpacerEl.style.height, '0px');
  assert.equal(context.getIndexedAlbum('rendered-1')?.name, 'Rendered Album');
}

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Neal Morse';
  context.state.view.primary_artist_groups = [{
    artist: 'Neal Morse',
    artist_display: 'Neal Morse',
    albums: [{ key: 'neal-1', name: 'One', tracks: [] }],
  }];
  context.state.view.family_artist_groups = [{
    artist: 'Cosmic Cathedral',
    artist_display: 'Cosmic Cathedral',
    albums: [{ key: 'cosmic-1', name: 'Deep Water', tracks: [] }],
  }];
  context.state.gallery.mainState = context.createGalleryMainState({
    familyArtists: [],
    familySelectionExplicit: true,
  });
  virtualGrid.setGroups = () => {
    containerEl.children = [];
    containerEl.innerHTML = '';
  };

  context.renderArtistGroups();

  assert.match(containerEl.innerHTML, /data-gallery-empty-selection/);
  assert.match(containerEl.innerHTML, /Select at least one artist in Artist Family\./);
  assert.doesNotMatch(containerEl.innerHTML, /Neal Morse|Cosmic Cathedral/);
}

// An artist shown with no albums in the selected sources says so and offers every source
// again (owner, 2026-12-01).
{
  const { context, containerEl } = createRuntimeContext();
  context.ButtonComponent ||= require('../../../music_app/static/js/button-component.js');
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Source filter artist';
  context.state.view.primary_artist_groups = [{
    artist: 'Source filter artist',
    albums: [{ key: 'main-1', name: 'Main Album', library_root_category: 'main_library', tracks: [] }],
  }];
  virtualGrid.setGroups = () => { containerEl.innerHTML = ''; };
  context.state.gallery.mainState = context.createGalleryMainState({ sources: { main_library: false } });
  context.renderArtistGroups();
  assert.match(containerEl.innerHTML, /data-gallery-source-filter-empty/);
  assert.match(containerEl.innerHTML, /No albums in the selected sources/);
  assert.match(containerEl.innerHTML, /<button[^>]*data-gallery-show-all-sources[^>]*>.*Show all sources/);
  assert.doesNotMatch(containerEl.innerHTML, /Main Album/);
  // A repaint with no rows (the gallery revealed after the source switch's loader) keeps the notice.
  containerEl.innerHTML = '';
  virtualGrid.patchRenderedSections([]);
  assert.match(containerEl.innerHTML, /data-gallery-source-filter-empty/);
  context.state.gallery.mainState = context.reduceGalleryMainState(context.state.gallery.mainState, { type: 'show-all-sources' });
  assert.deepEqual({ ...context.state.gallery.mainState.sources }, { main_library: true, new_arrivals: true, hoard: true });
  context.state.view.primary_artist_groups = [];
  context.renderArtistGroups();
  assert.doesNotMatch(containerEl.innerHTML, /data-gallery-source-filter-empty/, 'an unfiltered empty artist keeps the plain empty gallery');
}

// A view the server could not be reached for says why it is empty.
{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Chris Buck';
  context.state.view.primary_artist_groups = [];
  context.state.view.artist_groups = [];
  context.state.ui = { ...(context.state.ui || {}), galleryUnreachable: null };
  context.state.ui.galleryUnreachable = "Can't reach the server to load Chris Buck, try again later";
  virtualGrid.setGroups = () => {
    containerEl.children = [];
    containerEl.innerHTML = '';
  };

  context.renderArtistGroups();

  assert.match(containerEl.innerHTML, /data-gallery-unreachable/);
  assert.match(containerEl.innerHTML, /data-offline-notice="message"/);
  assert.match(containerEl.innerHTML, /offline-notice__cloud/);
  assert.doesNotMatch(containerEl.innerHTML, /on-page-alert/, 'plain text, never the yellow alert');
  assert.match(containerEl.innerHTML, /<p class="offline-notice__title"><span class="offline-notice__cloud">.*<\/span>Server unavailable<\/p>/);
  assert.match(containerEl.innerHTML, /<p class="offline-notice__text">Can(&#39;|')t reach the server to load Chris Buck, try again later<\/p>/);
}

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.artist_groups = [{
    artist: 'Art Zoyd',
    artist_display: 'Art Zoyd',
    albums: [{ key: 'art-zoyd-1', name: 'Génération sans futur', tracks: [] }],
  }];
  context.state.gallery.mainState = context.createGalleryMainState({
    sources: { main_library: false, new_arrivals: false, hoard: false },
  });
  virtualGrid.setGroups = () => {
    containerEl.children = [];
    containerEl.innerHTML = '';
  };

  context.renderArtistGroups();

  assert.match(containerEl.innerHTML, /data-gallery-empty-selection/);
  assert.match(containerEl.innerHTML, /Select at least one of the sources to see the Library/);
  assert.doesNotMatch(containerEl.innerHTML, /Art Zoyd|Artist Family/);
}

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Mono';
  context.state.view.selected_artist_family_display_mode = 'chronological';
  context.state.view.primary_artist_groups = [
    {
      artist: 'Mono',
      artist_display: 'Mono',
      albums: [{ key: 'mono-1', name: 'Hymn to the Immortal Wind', album_artist: 'Mono', tracks: [] }],
    },
  ];
  context.state.view.family_artist_groups = [
    {
      artist: 'World\'s End Girlfriend',
      artist_display: 'World\'s End Girlfriend',
      albums: [{ key: 'weg-1', name: 'Palmless Prayer / Mass Murder Refrain', album_artist: 'World\'s End Girlfriend', tracks: [] }],
    },
  ];
  context.state.view.artist_groups = [
    {
      artist: 'Chronological',
      artist_display: 'Chronological',
      albums: [
        { key: 'weg-1', name: 'Palmless Prayer / Mass Murder Refrain', album_artist: 'World\'s End Girlfriend', tracks: [] },
        { key: 'mono-1', name: 'Hymn to the Immortal Wind', album_artist: 'Mono', tracks: [] },
      ],
    },
  ];
  virtualGrid.setGroups = () => {
    containerEl.children = [];
    containerEl.innerHTML = '';
  };

  context.renderArtistGroups();

  assert.match(containerEl.innerHTML, /Chronological[\s\S]*2 albums/);
  assert.doesNotMatch(containerEl.innerHTML, />Family</);
  assert.match(containerEl.innerHTML, /Palmless Prayer \/ Mass Murder Refrain/);
  assert.match(containerEl.innerHTML, /Hymn to the Immortal Wind/);
}

test('switching Cards to No info invalidates mounted card markup without replacing the virtual root or resetting scroll', () => {
  const { context, containerEl, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const album = {
    key: 'broadcast-tender-buttons',
    name: 'Tender Buttons',
    album_artist: 'Broadcast',
    year: 2005,
    release_type: 'studio',
    album_preference: { rating: 9 },
    tracks: [{ duration_seconds: 180 }],
  };
  context.state.view.selected_artist = 'Broadcast';
  context.state.view.primary_artist_groups = [{ artist: 'Broadcast', artist_display: 'Broadcast', albums: [album] }];
  context.state.gallery.mainState = context.createGalleryMainState({ view: 'cards' });
  scrollEl.scrollTop = 420;

  context.renderArtistGroups({ preserveScroll: true });
  const virtualRoot = virtualGrid.containerEl;
  const cardsMarkup = containerEl.innerHTML;
  const cardsRenderKey = context.getAlbumCardRenderKey(album, { displayMode: 'cards' });
  assert.match(cardsMarkup, /data-gallery-display="cards"/);
  assert.match(cardsMarkup, /class="album-subtitle gallery-card__metadata"><span class="gallery-card__artist" data-hover-label><span data-gallery-metadata-text>Broadcast<\/span><\/span><span class="gallery-card__year">· 2005<\/span><\/div>/);
  assert.doesNotMatch(cardsMarkup, /class="album-year"/);

  context.state.gallery.mainState = context.reduceGalleryMainState(
    context.state.gallery.mainState,
    { type: 'set-view', view: 'covers' },
  );
  context.renderArtistGroups({ preserveScroll: true });
  const coversRenderKey = context.getAlbumCardRenderKey(album, { displayMode: 'covers' });

  assert.strictEqual(virtualGrid.containerEl, virtualRoot);
  assert.equal(scrollEl.scrollTop, 420);
  assert.notEqual(cardsRenderKey, coversRenderKey, 'display mode must participate in retained-card cache identity');
  assert.match(containerEl.innerHTML, /data-gallery-display="covers"/);
  assert.doesNotMatch(containerEl.innerHTML, /Broadcast\s*·\s*2005/);
});

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  let receivedLayoutConfig = null;
  let receivedOptions = null;
  virtualGrid.setGroups = (...args) => {
    receivedOptions = args[3];
    receivedLayoutConfig = args[4];
  };
  context.state.view.gallery_display_mode = 'list';
  context.state.view.primary_artist_groups = [
    {
      artist: 'Renderer Carrier',
      artist_display: 'Renderer Carrier',
      albums: [{ key: 'renderer-carrier-1', name: 'Shared Layout', album_artist: 'Renderer Carrier', tracks: [] }],
    },
  ];

  context.renderArtistGroups({ preserveScroll: true });

  assert.deepEqual(JSON.parse(JSON.stringify(receivedOptions)), {
    preserveScroll: true,
    showArtistSectionHeaders: true,
  });
  assert.equal(receivedLayoutConfig, context.CARD_GALLERY_LAYOUT_CONFIG);
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const receivedOptions = [];
  virtualGrid.setGroups = (...args) => {
    receivedOptions.push(args[3]);
  };
  context.state.view.query = '';
  context.state.view.payload_tier = 'full';
  context.state.view.initial_view_partial = false;
  context.state.view.selected_artist = 'Control Signal Partner';
  context.state.view.primary_artist_groups = [{
    artist: 'Control Signal Partner',
    albums: [{ key: 'partner-1', name: 'Partner 1', tracks: [] }],
  }];
  context.state.view.family_artist_groups = [{
    artist: 'Control Signal Lead',
    albums: [{ key: 'lead-1', name: 'Control Lead Solo', tracks: [] }],
  }];

  context.renderArtistGroups({ preserveScroll: true });
  assert.deepEqual(
    JSON.parse(JSON.stringify(receivedOptions[0])),
    { preserveScroll: true, showArtistSectionHeaders: true },
  );

  context.state.view.initial_view_partial = true;
  context.renderArtistGroups({ preserveScroll: true });
  assert.deepEqual(
    JSON.parse(JSON.stringify(receivedOptions[1])),
    { preserveScroll: true, showArtistSectionHeaders: true },
  );
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'БИ-2';

  virtualGrid.setGroups(
    [
      {
        artist: 'БИ-2',
        artist_display: 'БИ-2',
        albums: [{ key: 'bi2-1', name: 'Аллилуйя', album_artist: 'БИ-2', tracks: [] }],
      },
    ],
    [],
    null,
    {},
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  assert.equal(virtualGrid.bufferSectionsOverride, 0);

  virtualGrid.setGroups(
    [
      {
        artist: 'БИ-2',
        artist_display: 'БИ-2',
        albums: [{ key: 'bi2-1', name: 'Аллилуйя', album_artist: 'БИ-2', tracks: [] }],
      },
    ],
    [],
    null,
    { preserveScroll: true },
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  assert.equal(virtualGrid.bufferSectionsOverride, null);
}

{
  const { context } = createRuntimeContext();
  vm.runInContext('albumHasDisplayCover = () => true;', context);
  const visibleCoverHtml = vm.runInContext(
    'buildAlbumCardCoverHtml({ key: "bi2-1", name: "Иномарки", album_artist: "БИ-2", cover_ref: "covers/1.jpg", tracks: [] }, { coverPriority: "visible" })',
    context,
  );
  const nearCoverHtml = vm.runInContext(
    'buildAlbumCardCoverHtml({ key: "bi2-2", name: "Горизонт событий", album_artist: "БИ-2", cover_ref: "covers/2.jpg", tracks: [] }, { coverPriority: "near" })',
    context,
  );
  const backgroundCoverHtml = vm.runInContext(
    'buildAlbumCardCoverHtml({ key: "bi2-3", name: "Луна-парк", album_artist: "БИ-2", cover_ref: "covers/3.jpg", tracks: [] }, { coverPriority: "background" })',
    context,
  );

  assert.match(visibleCoverHtml, /loading="eager"/);
  assert.match(visibleCoverHtml, /fetchpriority="high"/);
  assert.match(visibleCoverHtml, /data-gallery-cover-priority="visible"/);
  assert.match(visibleCoverHtml, /data-cover-visual-state="pending"/);
  assert.match(visibleCoverHtml, /aria-hidden="true"/);
  assert.match(visibleCoverHtml, /onload="handleAlbumDisplayCoverImageLoad\(this\)"/);
  assert.match(nearCoverHtml, /loading="lazy"/);
  assert.match(nearCoverHtml, /data-gallery-cover-priority="near"/);
  assert.match(nearCoverHtml, /data-gallery-cover-src="/);
  assert.match(backgroundCoverHtml, /loading="lazy"/);
  assert.match(backgroundCoverHtml, /fetchpriority="low"/);
  assert.match(backgroundCoverHtml, /data-gallery-cover-priority="background"/);
  context.state.view.selected_artist = 'БИ-2';
  context.__selectedPrioritySection = {
    kind: 'artist',
    sectionKey: 'primary:БИ-2:0',
    sectionType: 'primary',
    top: 0,
    blocksHeight: 1100,
    blockOffsets: [0, 800],
    blockHeights: [300, 300],
    blocksData: [
      { kind: 'albums', albums: [{ key: 'visible', name: 'Visible', album_artist: 'БИ-2', cover_ref: 'covers/visible.jpg', tracks: [] }] },
      { kind: 'albums', albums: [{ key: 'offscreen', name: 'Offscreen', album_artist: 'БИ-2', cover_ref: 'covers/offscreen.jpg', tracks: [] }] },
    ],
    group: { artist: 'БИ-2', artist_display: 'БИ-2', albums: [] },
  };
  const selectedArtistHtml = vm.runInContext(
    'virtualGrid.renderSection(__selectedPrioritySection, 0, 400, { viewportTop: 0, viewportBottom: 400 })',
    context,
  );
  assert.match(selectedArtistHtml, /data-gallery-cover-priority="visible"/);
  assert.match(selectedArtistHtml, /data-gallery-cover-priority="background"/);
  assert.match(
    galleryCssSource,
    /\.album-card \.cover img\[data-cover-visual-state="pending"\] \{ visibility: hidden; \}/,
  );
  assert.match(
    galleryCssSource,
    /\.album-card \.cover img\[data-cover-visual-state="ready"\] \{ visibility: visible; \}/,
  );
}

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const albums = Array.from({ length: 6 }, (_value, index) => ({
    key: `all-artists-${index}`,
    name: `All Artists Album ${index}`,
    album_artist: `Artist ${index}`,
    album_rating: 8,
    hasCover: true,
    tracks: [],
  }));

  virtualGrid.setGroups(
    [{
      artist: 'All artists',
      artist_display: 'All artists',
      albums,
    }],
    [],
    null,
    {},
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  assert.equal(
    (containerEl.innerHTML.match(/<img /g) || []).length,
    6,
    'every on-screen All Artists cover should enter the foreground scheduler immediately',
  );
  assert.equal((containerEl.innerHTML.match(/loading="eager"/g) || []).length, 6);
  assert.equal(context.galleryCoverFamilyPrefetchEnsures, 0);
  assert.equal((containerEl.innerHTML.match(/fetchpriority="high"/g) || []).length, 6);
  assert.doesNotMatch(containerEl.innerHTML, /data-deferred-cover-src=/);
}

{
  const { context, containerEl, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Neal Morse';
  // Three columns: the two rows on screen hold six of the seven covers.
  scrollEl.clientWidth = 760;
  const albums = Array.from({ length: 7 }, (_value, index) => ({
    key: `neal-${index}`,
    name: `Neal Album ${index}`,
    album_artist: 'Neal Morse',
    album_rating: 8,
    hasCover: true,
    tracks: [],
  }));

  virtualGrid.setGroups(
    [
      {
        artist: 'Neal Morse',
        artist_display: 'Neal Morse',
        albums,
      },
    ],
    [],
    null,
    {},
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  assert.equal((containerEl.innerHTML.match(/loading="eager"/g) || []).length, 6);
  assert.equal(context.galleryCoverFamilyPrefetchEnsures, 1);
  assert.equal(context.galleryCoverFamilyPrefetchReconciliations.length, 1);
  assert.equal(
    context.galleryCoverFamilyPrefetchReconciliations[0].productionUrls.length,
    7,
    'selected-family browsing must reconcile every family cover for cache-only background prefetch',
  );
  assert.equal(
    context.galleryCoverFamilyPrefetchReconciliations[0].generation,
    virtualGrid._coverLoadGeneration,
  );
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  context.state.view.selected_artist = 'Neal Morse';
  const group = (artist, names) => ({
    artist,
    artist_display: artist,
    albums: names.map((name) => ({
      key: `${artist}:${name}`,
      name,
      album_artist: artist,
      hasCover: true,
      tracks: [],
    })),
  });
  const primary = [group('Neal Morse', ['Joseph'])];
  const fullFamily = [
    group('Transatlantic', ['Bridge Across Forever']),
    group('Flying Colors', ['Second Nature']),
  ];

  virtualGrid.setGroups(primary, fullFamily, null, {});
  context.state.view.related_filter_artists = ['Transatlantic'];
  virtualGrid.setGroups([], [fullFamily[0]], null, { preserveScroll: true });

  assert.equal(context.galleryCoverFamilyPrefetchReconciliations.length, 2);
  assert.deepEqual(
    [...context.galleryCoverFamilyPrefetchReconciliations[1].productionUrls].sort(),
    [
      '/covers/Bridge%20Across%20Forever',
      '/covers/Joseph',
      '/covers/Second%20Nature',
    ],
    'an early family-chip filter must not shrink the selected-family background prefetch universe',
  );
  context.state.view.related_filter_artists = [];
  virtualGrid.setGroups(primary, [fullFamily[0]], null, { preserveScroll: true });
  assert.deepEqual(
    [...context.galleryCoverFamilyPrefetchReconciliations[2].productionUrls].sort(),
    ['/covers/Bridge%20Across%20Forever', '/covers/Joseph'],
    'an authoritative unfiltered refresh must replace stale selected-family URLs',
  );
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const activeImage = vm.runInContext('new HTMLImageElement()', context);
  context.state.view.selected_artist = 'Neal Morse';
  context.__rows = [activeImage];

  virtualGrid.onPointerDown({
    target: {
      closest(selector) {
        assert.equal(selector, '[data-open-tracklist="1"][data-album-key], .album-card, .family-artist-header [data-artist-info-trigger]');
        return { dataset: { albumKey: 'neal morse::neal morse' } };
      },
    },
  });

  assert.equal(activeImage.getAttribute('src'), '/cover/old');
  assert.equal(activeImage.getAttribute('srcset'), '/cover?path=old 1x');
  assert.equal(activeImage.getAttribute('loading'), 'eager');
  assert.equal(activeImage.getAttribute('fetchpriority'), 'high');
}

test('selected primary section remains mounted while browsing related family sections', () => {
  const { context, containerEl, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const albums = (artist, count) => Array.from({ length: count }, (_value, index) => ({
    album_artist: artist,
    key: `${artist}-${index}`,
    name: `${artist} ${index + 1}`,
    tracks: [],
  }));

  context.state.view.selected_artist = 'Selected Artist';
  virtualGrid.setGroups(
    [{ artist: 'Selected Artist', albums: albums('Selected Artist', 10) }],
    [
      { artist: 'Family One', albums: albums('Family One', 10) },
      { artist: 'Family Two', albums: albums('Family Two', 10) },
    ],
    null,
    {},
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  assert.match(containerEl.innerHTML, /aria-label="Open Selected Artist 10 tracklist"/);
  scrollEl.scrollTop = Math.max(0, virtualGrid.totalHeight - scrollEl.clientHeight);
  virtualGrid.render(true);

  assert.match(containerEl.innerHTML, /<h2 class="artist-name">Selected Artist<\/h2>[\s\S]*10 albums/);
  assert.match(containerEl.innerHTML, /<h2 class="artist-name">Family Two<\/h2>[\s\S]*10 albums/);
});

test('deferred pointer render retains the scroll frame owner across a render generation change', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  context.cancelBrowserAnimationFrame = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  virtualGrid.sections = [];
  virtualGrid.totalHeight = 0;

  virtualGrid.onPointerDown({
    pointerId: 91,
    target: {
      closest() {
        return { dataset: { albumKey: 'ddt::studio-recordings' } };
      },
    },
  });
  scrollEl.scrollTop = 240;
  virtualGrid.onScroll();
  const scrollFrameOwner = virtualGrid.diagnostics.latestScroll.renderRafOwner;
  scheduledFrames.shift()();
  virtualGrid._renderGeneration += 1;

  context.document.dispatchEvent({ type: 'pointerup', pointerId: 91 });
  scheduledFrames.shift()();

  assert.equal(virtualGrid.diagnostics.latestRender.renderRafOwner, scrollFrameOwner);
});

test('row measurement waits to restore its anchor until the pointer-deferred render flushes', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const scheduledFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledFrames.push(callback);
    return scheduledFrames.length;
  };
  context.cancelBrowserAnimationFrame = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  virtualGrid.scheduleVisibleAlbumDetailPrewarm = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.renderSection = () => '';
  virtualGrid.patchRenderedSections = () => {};
  const anchor = { albumKey: 'cold-album', scrollTop: 15796, offsetTop: 130 };
  const restored = [];
  virtualGrid.captureScrollAnchor = () => anchor;
  virtualGrid.stabilizeScrollAfterMeasurement = value => restored.push(value);
  virtualGrid.recalculate = () => true;
  const section = {
    kind: 'artist',
    sectionKey: 'artist:all:Cold Artist:0',
    blockHeights: [120],
    blockMeasureKeys: ['row:1:cold-album'],
    measuredBlockKeys: [''],
  };
  virtualGrid.sections = [section];
  virtualGrid.sectionByKey = new Map([[section.sectionKey, section]]);
  context.__rows = [createMeasuredRow(section.sectionKey, 0, { rowHeight: 360 })];
  context.__rowSelectorQueryCount = 1;

  virtualGrid.onPointerDown({
    pointerId: 92,
    target: { closest: () => ({ dataset: { albumKey: 'cold-album' } }) },
  });
  virtualGrid.measureRenderedRows();

  assert.deepEqual(restored, [], 'the old DOM cannot restore the measured anchor');
  context.document.dispatchEvent({ type: 'pointerup', pointerId: 92 });
  scheduledFrames.shift()();
  assert.deepEqual(restored, [anchor]);
});

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  let patchCount = 0;
  virtualGrid.patchRenderedSections = () => {
    patchCount += 1;
  };
  virtualGrid.scheduleMeasureRows = () => {};
  virtualGrid.scheduleVisibleAlbumDetailPrewarm = () => {};
  virtualGrid.sections = [];
  virtualGrid.totalHeight = 0;

  virtualGrid.onPointerDown({
    pointerId: 41,
    target: {
      closest(selector) {
        assert.equal(selector, '[data-open-tracklist="1"][data-album-key], .album-card, .family-artist-header [data-artist-info-trigger]');
        return { dataset: { albumKey: 'neal morse::joseph' } };
      },
    },
  });
  virtualGrid.render(true, { preserveExistingChildren: true });
  virtualGrid.render(false);

  assert.equal(patchCount, 0, 'mounted gallery DOM must remain stable during the active pointer gesture');
  const scheduledGestureFrames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    scheduledGestureFrames.push(callback);
    return scheduledGestureFrames.length;
  };
  context.document.dispatchEvent({ type: 'pointerup', pointerId: 41 });
  assert.equal(patchCount, 0, 'pointerup must not patch the target before the browser dispatches click');
  scheduledGestureFrames.shift()();
  assert.equal(patchCount, 1, 'the latest deferred render must flush once when the pointer gesture ends');

  virtualGrid.onPointerDown({
    pointerId: 42,
    target: {
      closest() {
        return { dataset: { albumKey: 'neal morse::joseph' } };
      },
    },
  });
  virtualGrid.render(true);
  context.document.dispatchEvent({ type: 'pointercancel', pointerId: 42 });
  scheduledGestureFrames.shift()();
  assert.equal(patchCount, 2, 'pointer cancellation must release and flush the gesture guard');

  virtualGrid.destroy();
  assert.equal(context.__documentListeners.get('pointerup')?.length || 0, 0);
  assert.equal(context.__documentListeners.get('pointercancel')?.length || 0, 0);
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const snowWhiteIdentity = 'snow-white-and-the-seven-dwarfs';
  const sectionKeys = [
    'artist:all:Frank Churchill:8',
    'artist:all:Frank Churchill / Leigh Harline / Larry Morey:9',
    'artist:all:Frank Churchill / Leigh Harline / Larry Morey / Frank Churchill / Larry Morey:10',
    'artist:all:Larry Morey:11',
    'artist:all:Leigh Harline:12',
  ];
  const makeSection = (sectionKey) => ({
    dataset: { virtualSectionKey: sectionKey },
    getAttribute(name) {
      return name === 'data-virtual-section-key' ? sectionKey : '';
    },
  });
  const makeCard = (section, index, decoded = true) => {
    const image = new context.HTMLImageElement();
    image.complete = decoded;
    image.naturalWidth = decoded ? 480 : 0;
    return {
      index,
      getAttribute(name) {
        if (name === 'data-gallery-card-key') return snowWhiteIdentity;
        if (name === 'data-gallery-card-render-key') return 'same-snow-white-render';
        return '';
      },
      closest(selector) {
        assert.equal(selector, '[data-virtual-section-key]');
        return section;
      },
      querySelector(selector) {
        return selector === '.cover img' || selector === 'img[data-production-cover-src]'
          ? image
          : null;
      },
    };
  };
  const retainedSections = sectionKeys.map(makeSection);
  const retainedCards = retainedSections.map((section, index) => makeCard(section, index));

  virtualGrid.rememberRenderedAlbumCards({
    querySelectorAll(selector) {
      assert.equal(selector, '.album-card[data-gallery-card-key]');
      return retainedCards;
    },
  });

  assert.equal(
    virtualGrid.albumCardNodeCache.size,
    retainedCards.length,
    'the same album rendered under five artist headings must retain five section-owned nodes',
  );

  const replacements = [];
  retainedSections.forEach((section, index) => {
    const nextCard = makeCard(section, index, false);
    nextCard.replaceWith = (node) => replacements.push(node);
    virtualGrid.reuseRenderedAlbumCards({
      dataset: section.dataset,
      getAttribute: section.getAttribute,
      querySelectorAll() { return [nextCard]; },
    });
  });

  assert.deepEqual(
    replacements,
    retainedCards,
    'virtual reconciliation must not move one album-card node through repeated artist-section occurrences',
  );

  const measuredSections = sectionKeys.map((sectionKey) => ({
    sectionKey: sectionKey.replace(/^artist:/, ''),
    blockHeights: [420],
    blockMeasureKeys: ['row:4:snow-white'],
    measuredBlockKeys: [''],
  }));
  virtualGrid.sectionByKey = new Map(measuredSections.map((section) => [section.sectionKey, section]));
  context.__rows = measuredSections.map((section) => createMeasuredRow(section.sectionKey, 0, { rowHeight: 439 }));
  virtualGrid.measureRenderedRows();
  assert.deepEqual(
    measuredSections.map((section) => section.blockHeights[0]),
    [439, 439, 439, 439, 439],
    'each repeated section row must remain measurable instead of collapsing after node reuse',
  );
}

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const buildAlbums = (artist, prefix) => Array.from({ length: 120 }, (_value, index) => ({
    album_artist: artist,
    cover_ref: `covers/${prefix}-${index}.jpg`,
    hasCover: true,
    key: `${prefix}-${index}`,
    name: `${prefix} Album ${index + 1}`,
    tracks: [],
  }));
  const primaryAlbums = buildAlbums('Large Family Lead', 'lead');
  const familyAlbums = buildAlbums('Large Family Partner', 'partner');
  context.state.view.query = '';
  context.state.view.payload_tier = 'full';
  context.state.view.initial_view_partial = false;
  context.state.view.selected_artist = 'Large Family Lead';
  context.state.view.primary_artist_groups = [{
    artist: 'Large Family Lead',
    artist_display: 'Large Family Lead',
    albums: primaryAlbums,
  }];
  context.state.view.family_artist_groups = [{
    artist: 'Large Family Partner',
    artist_display: 'Large Family Partner',
    albums: familyAlbums,
  }];

  context.renderArtistGroups();

  const retainedAlbumCount = virtualGrid.sections
    .filter((section) => section.kind === 'artist')
    .reduce((count, section) => count + section.group.albums.length, 0);
  const mountedAlbumCount = (
    containerEl.innerHTML.match(/data-gallery-card-key=/g) || []
  ).length;
  assert.equal(retainedAlbumCount, primaryAlbums.length + familyAlbums.length);
  assert.ok(
    mountedAlbumCount < retainedAlbumCount,
    `expected viewport virtualization to mount fewer than ${retainedAlbumCount} albums; mounted ${mountedAlbumCount}`,
  );
  assert.ok(
    virtualGrid.diagnostics.latestRender.sections.every((section) => (
      section.firstBlockIndex === null
      || section.lastBlockIndex < 119
    )),
    'the initial viewport must not queue every row block in a large complete family',
  );
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const retainedImage = new context.HTMLImageElement();
  retainedImage.complete = true;
  retainedImage.naturalWidth = 480;
  const retainedCover = {
    querySelector(selector) {
      return selector === 'img[data-production-cover-src]' ? retainedImage : null;
    },
  };
  const retainedCard = {
    isConnected: false,
    parentNode: {
      removeChild(node) { node.parentNode = null; },
    },
    childNodes: [retainedCover, { kind: 'metadata' }, { kind: 'actions' }],
    attributes: {
      'data-gallery-card-key': 'compact-retained-card',
      'data-gallery-card-render-key': 'same-render',
    },
    getAttribute(name) { return this.attributes[name] || ''; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    querySelector(selector) {
      if (selector === '.cover') return retainedCover;
      if (selector === '.cover img' || selector === 'img[data-production-cover-src]') return retainedImage;
      return null;
    },
    replaceChildren(...children) { this.childNodes = children; },
    remove() { this.parentNode?.removeChild(this); },
  };
  virtualGrid.albumCardNodeCache.set('compact-retained-card', retainedCard);

  virtualGrid.releaseDetachedAlbumCardAncestors();

  assert.deepEqual(
    retainedCard.childNodes,
    [retainedCover],
    'detached cache entries must discard non-cover card DOM',
  );
  assert.equal(retainedCard.parentNode, null);

  let nextCard;
  let nextCover = {
    replaceWith(node) {
      nextCard.childNodes[0] = node;
      nextCover = node;
    },
  };
  const nextMetadata = { kind: 'fresh-metadata' };
  const nextActions = { kind: 'fresh-actions' };
  let replacement = null;
  nextCard = {
    childNodes: [nextCover, nextMetadata, nextActions],
    attributes: {
      'data-gallery-card-key': 'compact-retained-card',
      'data-gallery-card-render-key': 'same-render',
    },
    getAttribute(name) { return this.attributes[name] || ''; },
    querySelector(selector) { return selector === '.cover' ? nextCover : null; },
    replaceWith(node) { replacement = node; },
  };
  virtualGrid.reuseRenderedAlbumCards({
    querySelectorAll() { return [nextCard]; },
  });

  assert.equal(nextCover, retainedCover, 'the decoded cover subtree must move into the fresh card');
  assert.equal(replacement, retainedCard, 'the compact cache shell must regain the fresh card content');
  assert.deepEqual(retainedCard.childNodes, [retainedCover, nextMetadata, nextActions]);
  assert.equal(retainedCard.getAttribute('data-gallery-card-cover-only'), '');
  assert.equal(virtualGrid.albumCardNodeCache.get('compact-retained-card'), retainedCard);
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const retainedImage = new context.HTMLImageElement();
  retainedImage.complete = true;
  retainedImage.naturalWidth = 480;
  retainedImage.setAttribute(
    'data-production-cover-src',
    'http://127.0.0.1:4173/cover/joseph?size=480&v=initial',
  );
  retainedImage.setAttribute('src', 'blob:http://127.0.0.1/revoked-joseph');
  context.galleryCoverPreviewCache = {
    hasActive(productionUrl) {
      assert.match(productionUrl, /\/cover\/joseph/);
      return false;
    },
  };
  const retainedCard = {
    attributes: {
      'data-gallery-card-key': 'neal::joseph-2023',
      'data-gallery-card-render-key': 'same-cover-and-metadata',
    },
    getAttribute(name) { return this.attributes[name] || ''; },
    querySelector(selector) {
      if (selector !== '.cover img' && selector !== 'img[data-production-cover-src]') return null;
      return retainedImage;
    },
  };
  let replacement = null;
  const nextCard = {
    attributes: {
      'data-gallery-card-key': 'neal::joseph-2023',
      'data-gallery-card-render-key': 'same-cover-and-metadata',
    },
    getAttribute(name) { return this.attributes[name] || ''; },
    replaceWith(node) { replacement = node; },
  };
  virtualGrid.rememberRenderedAlbumCards({
    querySelectorAll(selector) {
      assert.equal(selector, '.album-card[data-gallery-card-key]');
      return [retainedCard];
    },
  });
  virtualGrid.reuseRenderedAlbumCards({
    querySelectorAll(selector) {
      assert.equal(selector, '.album-card[data-gallery-card-key]');
      return [nextCard];
    },
  });

  assert.equal(replacement, retainedCard, 'the decoded card node should survive regrouping and virtual-row reconciliation');
  assert.equal(
    retainedImage.getAttribute('data-gallery-cover-src'),
    '',
    'a retained decoded node must not queue redundant browser decoding',
  );
  assert.equal(
    retainedImage.getAttribute('src'),
    'blob:http://127.0.0.1/revoked-joseph',
    'revoking an already decoded blob must not discard the retained image pixels',
  );
}

{
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const cards = Array.from({ length: 60 }, (_value, index) => ({
    getAttribute(name) {
      return name === 'data-gallery-card-key' ? `decoded-${index}` : 'same-render';
    },
    querySelector(selector) {
      if (selector !== '.cover img') return null;
      const image = new context.HTMLImageElement();
      image.complete = true;
      image.naturalWidth = 480;
      return image;
    },
  }));
  virtualGrid.rememberRenderedAlbumCards({ querySelectorAll() { return cards; } });
  assert.equal(virtualGrid.albumCardNodeCache.size, 48, 'decoded detached-card retention must stay bounded');
  assert.equal(virtualGrid.albumCardNodeCache.has('decoded-0'), false, 'the oldest decoded card should be evicted first');

  const createCachedCard = (key, decoded) => {
    const image = new context.HTMLImageElement();
    image.complete = decoded;
    image.naturalWidth = decoded ? 480 : 0;
    if (!decoded) {
      image.setAttribute('data-cover-visual-state', 'pending');
      image.setAttribute('data-gallery-cover-loading', '1');
    }
    return {
      getAttribute(name) {
        if (name === 'data-gallery-card-key') return key;
        if (name === 'data-gallery-card-render-key') return 'same-render';
        return '';
      },
      querySelector(selector) {
        return selector === '.cover img' || selector === 'img[data-production-cover-src]'
          ? image
          : null;
      },
    };
  };
  const decodedCards = Array.from(
    { length: 10 },
    (_value, index) => createCachedCard(`decoded-priority-${index}`, true),
  );
  virtualGrid.albumCardNodeCache.clear();
  virtualGrid.rememberRenderedAlbumCards({ querySelectorAll() { return decodedCards; } });
  const pendingCards = Array.from(
    { length: 48 },
    (_value, index) => createCachedCard(`pending-deep-${index}`, false),
  );
  virtualGrid.rememberRenderedAlbumCards({ querySelectorAll() { return pendingCards; } });
  assert.equal(virtualGrid.albumCardNodeCache.size, 48, 'mixed detached-card retention must stay bounded');
  decodedCards.forEach((_card, index) => {
    assert.equal(
      virtualGrid.albumCardNodeCache.has(`decoded-priority-${index}`),
      true,
      'queued deep-window placeholders must not evict a decoded navigation return window',
    );
  });
  assert.equal(
    virtualGrid.albumCardNodeCache.has('pending-deep-0'),
    false,
    'the oldest pending node should yield before a decoded node',
  );

  const inFlightImage = new context.HTMLImageElement();
  inFlightImage.complete = false;
  inFlightImage.naturalWidth = 0;
  inFlightImage.setAttribute('data-cover-visual-state', 'pending');
  inFlightImage.setAttribute('data-gallery-cover-loading', '1');
  inFlightImage.setAttribute('data-production-cover-src', '/cover/in-flight');
  const inFlightCard = {
    getAttribute(name) { return name === 'data-gallery-card-key' ? 'in-flight' : 'same-render'; },
    querySelector(selector) {
      return selector === '.cover img' || selector === 'img[data-production-cover-src]'
        ? inFlightImage
        : null;
    },
  };
  virtualGrid.rememberRenderedAlbumCards({ querySelectorAll() { return [inFlightCard]; } });
  assert.equal(
    virtualGrid.albumCardNodeCache.has('in-flight'),
    true,
    'same-render pending cards must survive measurement reconciliation without a detached duplicate request',
  );
  let pendingReplacement = null;
  context.galleryCoverPreviewCache = {
    hasActive() {
      throw new Error('pending retained requests must rearm without decoded object-URL lookup');
    },
  };
  virtualGrid._coverLoadGeneration += 1;
  virtualGrid.reuseRenderedAlbumCards({
    querySelectorAll() {
      return [{
        getAttribute(name) { return name === 'data-gallery-card-key' ? 'in-flight' : 'same-render'; },
        replaceWith(node) { pendingReplacement = node; },
      }];
    },
  });
  assert.equal(pendingReplacement, inFlightCard);
  assert.equal(inFlightImage.getAttribute('data-gallery-cover-src'), '/cover/in-flight');
  assert.equal(inFlightImage.getAttribute('data-gallery-cover-loading'), '');

  const enqueueCountBeforeActivation = context.galleryCoverSchedulerEnqueues.length;
  const retainedRoot = {
    querySelectorAll(selector) {
      // The rendered window also fits its new genre lists and its cards' editions; this root has neither.
      if (selector === '[data-metadata-pill-list]:not([data-metadata-pill-fit])' || selector.startsWith('.gallery-card__genre ')) return [];
      if (selector === '.album-card[data-gallery-display="cards"] .gallery-card-info--edition .album-title-button') return [];
      assert.equal(selector, 'img[data-gallery-cover-src]');
      return inFlightImage.getAttribute('data-gallery-cover-src') ? [inFlightImage] : [];
    },
  };
  virtualGrid.activateGalleryCoverImages(retainedRoot);
  virtualGrid.activateGalleryCoverImages(retainedRoot);
  const retainedEnqueues = context.galleryCoverSchedulerEnqueues.slice(enqueueCountBeforeActivation);
  assert.equal(retainedEnqueues.length, 1, 'activation must attach one fresh request token, not loop reenqueue');
  assert.equal(retainedEnqueues[0].productionUrl, '/cover/in-flight');
  assert.equal(retainedEnqueues[0].generation, virtualGrid._coverLoadGeneration);
  assert.equal(retainedEnqueues[0].image, inFlightImage);
  assert.equal(inFlightImage.getAttribute('data-gallery-cover-src'), '');
  assert.equal(inFlightImage.getAttribute('data-gallery-cover-loading'), '1');

  inFlightImage.complete = true;
  inFlightImage.naturalWidth = 480;
  inFlightImage.setAttribute('data-cover-visual-state', 'ready');
  virtualGrid.rememberRenderedAlbumCards({ querySelectorAll() { return [inFlightCard]; } });
  assert.equal(virtualGrid.albumCardNodeCache.has('in-flight'), true, 'the reattached image may settle decoded');

  virtualGrid.destroy();
  assert.equal(virtualGrid.albumCardNodeCache.size, 0, 'destroy must release every retained card node');
}

{
  const { context } = createRuntimeContext();
  const markup = context.albumCardHtml({
    key: 'stable-album-key',
    pathSignature: 'payload-dependent-track-paths',
    name: 'Joseph: Part One - The Dreamer',
    album_artist: 'Neal Morse',
    album_rating: 8,
    hasCover: true,
    tracks: [],
  });

  assert.match(markup, /data-gallery-card-key="stable-album-key"/);
  assert.doesNotMatch(markup, /data-gallery-card-key="payload-dependent-track-paths"/);

  const baseAlbum = {
    key: 'stable-album-key',
    name: 'Joseph: Part One - The Dreamer',
    album_artist: 'Neal Morse',
    cover_ref: 'X:/SyntheticMusic/Synthetic Artist/Synthetic Album/cover-original.jpg',
    hasCover: true,
    tracks: [],
  };
  const eagerKey = context.getAlbumCardRenderKey(baseAlbum, { coverPriority: 'visible' });
  const deferredKey = context.getAlbumCardRenderKey(baseAlbum, { coverPriority: 'near' });
  const remoteChangedKey = context.getAlbumCardRenderKey({
    ...baseAlbum,
    remote_cover_thumbnail_url: 'https://covers.example/joseph-new.jpg',
  });
  const editionChangedKey = context.getAlbumCardRenderKey({
    ...baseAlbum,
    edition: 'Deluxe Edition',
  });
  assert.equal(eagerKey, deferredKey, 'viewport scheduling hints must not replace an already-decoded semantic card');
  assert.notEqual(eagerKey, remoteChangedKey, 'remote fallback updates must invalidate retained local-cover cards');
  assert.notEqual(
    eagerKey,
    editionChangedKey,
    'edition changes must invalidate retained cards so their modal version identity stays current',
  );
  const persistedLocalPathChangedKey = context.getAlbumCardRenderKey({
    ...baseAlbum,
    cover_ref: 'X:/SyntheticMusic/Synthetic Artist/Synthetic Album/cover-persisted-replacement.jpg',
  });
  assert.equal(
    context.buildAlbumDisplayCoverUrl(baseAlbum),
    context.buildAlbumDisplayCoverUrl({ ...baseAlbum, cover_ref: 'X:/SyntheticMusic/Synthetic Artist/Synthetic Album/cover-persisted-replacement.jpg' }),
    'the optimistic display URL fixture intentionally stays unchanged',
  );
  assert.notEqual(
    eagerKey,
    persistedLocalPathChangedKey,
    'a persisted local cover path change must invalidate the retained card even when its optimistic display URL is unchanged',
  );
}

{
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const retainedNode = vm.runInContext(
    'virtualGrid.createRenderedSectionNode({ key: "artist:retained", html: "<section>Retained</section>" })',
    context,
  );
  const removedNode = vm.runInContext(
    'virtualGrid.createRenderedSectionNode({ key: "artist:removed", html: "<section>Removed</section>" })',
    context,
  );
  const retainedImage = vm.runInContext('new HTMLImageElement()', context);
  const removedImage = vm.runInContext('new HTMLImageElement()', context);
  retainedNode.__images = [retainedImage];
  removedNode.__images = [removedImage];
  containerEl.appendChild(retainedNode);
  containerEl.appendChild(removedNode);

  virtualGrid.patchRenderedSections([
    { key: 'artist:retained', html: '<section>Retained</section>' },
  ]);

  assert.equal(containerEl.children.includes(retainedNode), true);
  assert.equal(containerEl.children.includes(removedNode), false);
  assert.equal(retainedImage.getAttribute('src'), '/cover/old');
  assert.equal(retainedImage.getAttribute('srcset'), '/cover?path=old 1x');
  assert.equal(removedImage.getAttribute('src'), '/cover/old');
  assert.equal(removedImage.getAttribute('srcset'), '/cover?path=old 1x');
  assert.equal(removedImage.getAttribute('loading'), 'eager');
  assert.equal(removedImage.getAttribute('fetchpriority'), 'high');
}


{
  const { context } = createRuntimeContext();

  [1, 10].forEach((rating) => {
    const markup = context.albumCardHtml({
      key: `app-rated-${rating}`,
      name: `App Rated ${rating}`,
      album_artist: 'Rating Artist',
      album_rating: 4,
      tag_album_rating: 9,
      album_preference: { rating },
      tracks: [],
    });

    // The app's rating shows; the different rating in the files' tags is only said on hover.
    assert.match(markup, new RegExp(`<div class="rating-row" data-rating-value="${rating}" data-rating-maximum="10" title="The files' tags rate this album 9 out of 10\\. Album Haven keeps what you set here\\.">`));
    assert.match(
      markup,
      new RegExp(`<div class="stars" role="img" aria-label="Album rating ${rating}/10">`),
    );
    assert.match(markup, new RegExp(`<div class="rating-text">${rating}/10</div>`));
    assert.doesNotMatch(markup, /Album rating 4\/10|Album rating 9\/10/);
    assert.equal((markup.match(/<span class="star(?: filled)?">/g) || []).length, 10);
    assert.equal((markup.match(/<span class="star filled">/g) || []).length, rating);
    assert.equal((markup.match(/<span class="star">/g) || []).length, 10 - rating);
    assert.equal((markup.match(/&#9733;/g) || []).length, rating);
    assert.equal((markup.match(/&#9734;/g) || []).length, 10 - rating);
  });
}

{
  const { context } = createRuntimeContext();
  const invalidAppRatingCases = [
    ['album preference absent', {}],
    ['album preference null', { album_preference: null }],
    ['rating absent from album preference', { album_preference: {} }],
    ['rating explicitly cleared', { album_preference: { rating: null } }],
    ['rating undefined', { album_preference: { rating: undefined } }],
    ['numeric string', { album_preference: { rating: '7' } }],
    ['malformed string', { album_preference: { rating: 'excellent' } }],
    ['non-integer number', { album_preference: { rating: 7.5 } }],
    ['zero', { album_preference: { rating: 0 } }],
    ['negative', { album_preference: { rating: -1 } }],
    ['above ten', { album_preference: { rating: 11 } }],
    ['boolean', { album_preference: { rating: true } }],
  ];

  invalidAppRatingCases.forEach(([label, overlay]) => {
    const markup = context.albumCardHtml({
      key: `unrated-${label}`,
      name: `Unrated ${label}`,
      album_artist: 'Rating Artist',
      album_rating: 8,
      tag_album_rating: 9,
      tracks: [],
      ...overlay,
    });

    assert.match(markup, /class="rating-row"/, `${label} must render the rating row`);
    assert.match(
      markup,
      /<div class="stars" role="img" aria-label="Album unrated">/,
      `${label} must expose the unrated state to assistive technology`,
    );
    assert.equal(
      (markup.match(/<span class="star(?: filled)?">/g) || []).length,
      10,
      `${label} must render ten star positions`,
    );
    assert.equal(
      (markup.match(/<span class="star filled">/g) || []).length,
      0,
      `${label} must not fill any stars`,
    );
    assert.equal(
      (markup.match(/<span class="star">/g) || []).length,
      10,
      `${label} must render ten empty stars`,
    );
    assert.equal((markup.match(/&#9733;/g) || []).length, 0, `${label} must not render solid stars`);
    assert.equal((markup.match(/&#9734;/g) || []).length, 10, `${label} must render hollow stars`);
    assert.doesNotMatch(markup, /aria-label="Album rating/, `${label} must not invent numeric ARIA text`);
    assert.doesNotMatch(markup, /class="rating-text"/, `${label} must omit rating text`);
    assert.doesNotMatch(markup, /\/10/, `${label} must omit the rating denominator`);
  });
}

test('narrower viewport drops a column without exceeding the 100-scale card width', () => {
  const scenario = createResponsiveGalleryScenario(100, 760);
  const { context, scrollEl, section, virtualGrid } = scenario;
  const wide = {
    columns: virtualGrid.columns,
    gridTemplate: extractFirstGridTemplate(
      virtualGrid.renderSection(section, 0, Number.POSITIVE_INFINITY),
    ),
  };

  // Below three cards of 94% of the selected width.
  scrollEl.clientWidth = 708;
  virtualGrid.recalculate();
  const narrow = {
    columns: virtualGrid.columns,
    gridTemplate: extractFirstGridTemplate(
      virtualGrid.renderSection(section, 0, Number.POSITIVE_INFINITY),
    ),
  };

  assert.deepEqual(
    {
      galleryScalePercent: context.state.view.gallery_scale_percent,
      wide,
      narrow,
    },
    {
      galleryScalePercent: 100,
      wide: {
        columns: 3,
        gridTemplate: 'repeat(3, minmax(0, 242.666px))',
      },
      narrow: {
        columns: 2,
        gridTemplate: 'repeat(2, minmax(0, 345px))',
      },
    },
  );
});

test('selected gallery scale controls the breakpoint while cards fill available width', () => {
  const scenario = createResponsiveGalleryScenario(125, 940);
  const { context, scrollEl, section, virtualGrid } = scenario;
  const wide = {
    columns: virtualGrid.columns,
    gridTemplate: extractFirstGridTemplate(
      virtualGrid.renderSection(section, 0, Number.POSITIVE_INFINITY),
    ),
  };

  scrollEl.clientWidth = 876;
  virtualGrid.recalculate();
  const narrow = {
    columns: virtualGrid.columns,
    gridTemplate: extractFirstGridTemplate(
      virtualGrid.renderSection(section, 0, Number.POSITIVE_INFINITY),
    ),
  };

  assert.deepEqual(
    {
      galleryScalePercent: context.state.view.gallery_scale_percent,
      wide,
      narrow,
    },
    {
      galleryScalePercent: 125,
      wide: {
        columns: 3,
        gridTemplate: 'repeat(3, minmax(0, 302.666px))',
      },
      narrow: {
        columns: 2,
        gridTemplate: 'repeat(2, minmax(0, 429px))',
      },
    },
  );
});

test('responsive gallery uses one precise track width for its model and rendered rows', () => {
  const { scrollEl, section, virtualGrid } = createResponsiveGalleryScenario(100, 760);
  const gridTemplate = extractFirstGridTemplate(
    virtualGrid.renderSection(section, 0, Number.POSITIVE_INFINITY),
  );

  assert.equal(virtualGrid.cardTrackWidth, 242.666);
  assert.equal(
    gridTemplate,
    `repeat(${virtualGrid.columns}, minmax(0, ${virtualGrid.cardTrackWidth}px))`,
  );
  assert.ok(
    virtualGrid.cardTrackWidth * virtualGrid.columns
      + virtualGrid.columnGap * (virtualGrid.columns - 1)
      <= scrollEl.clientWidth - 4,
  );
});

test('responsive gallery full rows leave at most one pixel unused', () => {
  const { scrollEl, virtualGrid } = createResponsiveGalleryScenario(100, 760);
  const availableWidth = scrollEl.clientWidth - 4;
  const usedWidth = virtualGrid.cardTrackWidth * virtualGrid.columns
    + virtualGrid.columnGap * (virtualGrid.columns - 1);

  assert.ok(
    Math.abs(availableWidth - usedWidth) <= 1,
    `expected full row to fill ${availableWidth}px, used ${usedWidth}px`,
  );
});

test('Artist Tree settlement adds a column with precise tracks and bounded unused width', () => {
  const { scrollEl, virtualGrid } = createResponsiveGalleryScenario(100, 1672, 32);
  const initialCardTrackWidth = virtualGrid.cardTrackWidth;
  assert.equal(virtualGrid.columns, 7);

  // Folding the tree widens the gallery by 256px (320px expanded, 64px folded).
  scrollEl.clientWidth = 1928;
  virtualGrid.onResize({ artistTreeSettlement: true });

  assert.equal(virtualGrid.columns, 8);
  assert.ok(virtualGrid.cardTrackWidth >= 240 * 0.94 && initialCardTrackWidth >= 240 * 0.94,
    'a full row never shrinks cards below 94% of the selected size');
  const usedWidth = virtualGrid.cardTrackWidth * virtualGrid.columns
    + virtualGrid.columnGap * (virtualGrid.columns - 1);
  assert.ok(usedWidth <= 1924);
  assert.ok(1924 - usedWidth <= 1);
});

// Owner 2026-12-07 (Sandbox1): docking DevTools narrowed the gallery and its cards grew to about 295px in four
// columns; folding and expanding the side panel brought back the normal size. A width change must draw the
// gallery a fresh load draws at that width, whichever path delivered it.
test('a resized gallery lays out exactly as a fresh load and an artist-tree settlement at the new width', () => {
  for (const [from, to] of [[1600, 1240], [1240, 1600], [1104, 1280], [1848, 1672], [980, 760]]) {
    const fresh = createResponsiveGalleryScenario(100, to, 60).virtualGrid;
    const resized = createResponsiveGalleryScenario(100, from, 60);
    resized.scrollEl.clientWidth = to;
    resized.virtualGrid.onResize();
    const settled = createResponsiveGalleryScenario(100, from, 60);
    settled.virtualGrid.captureScrollAnchor = () => null;
    settled.scrollEl.clientWidth = to;
    settled.virtualGrid.onArtistTreeSettled();
    const expected = { columns: fresh.columns, cardTrackWidth: fresh.cardTrackWidth };
    for (const [path, grid] of [['window resize', resized.virtualGrid], ['artist-tree settlement', settled.virtualGrid]]) {
      assert.deepEqual({ columns: grid.columns, cardTrackWidth: grid.cardTrackWidth }, expected,
        `${path} from ${from}px to ${to}px`);
    }
  }
  const narrowed = createResponsiveGalleryScenario(100, 1240, 60).virtualGrid;
  assert.equal(narrowed.columns, 5, 'the DevTools-narrowed gallery keeps a fifth column');
  assert.ok(narrowed.cardTrackWidth < 240, `cards stay near their selected size, got ${narrowed.cardTrackWidth}px`);
});

test('the gallery follows its scroll surface width through one coalesced frame', () => {
  const { context, scrollEl } = createRuntimeContext();
  const observers = [];
  context.ResizeObserver = class {
    constructor(callback) { this.callback = callback; this.observed = []; observers.push(this); }
    observe(element) { this.observed.push(element); }
    disconnect() { this.observed = []; }
  };
  const frames = [];
  context.scheduleBrowserAnimationFrame = (callback) => { frames.push(callback); return frames.length; };
  const rail = { classList: { transitioning: false, contains(name) { return name === 'is-transitioning' && this.transitioning; } } };
  const getElementById = context.document.getElementById;
  context.document.getElementById = id => (id === 'shell-navigation-rail' ? rail : getElementById(id));
  const grid = vm.runInContext('new VirtualArtistGrid()', context);
  assert.equal(observers.length, 1, 'one observer follows the gallery width');
  assert.deepEqual(observers[0].observed, [scrollEl]);
  grid.sections = createResponsiveGalleryScenario(100, 1600, 60).virtualGrid.sections;
  scrollEl.clientWidth = 1600;
  grid.recalculate();
  const relayouts = [];
  const recalculate = grid.recalculate.bind(grid);
  grid.recalculate = (options) => { relayouts.push(options); return recalculate(options); };
  const deliver = () => observers[0].callback([{ target: scrollEl }]);

  scrollEl.clientWidth = 1240;
  deliver();
  deliver();
  assert.equal(frames.length, 1, 'repeated size notifications share one frame');
  assert.equal(relayouts.length, 0, 'the notification itself does no layout work');
  frames.shift()();
  assert.equal(relayouts.length, 1);
  const fresh = createResponsiveGalleryScenario(100, 1240, 60).virtualGrid;
  assert.deepEqual({ columns: grid.columns, cardTrackWidth: grid.cardTrackWidth },
    { columns: fresh.columns, cardTrackWidth: fresh.cardTrackWidth });

  deliver();
  frames.shift()();
  assert.equal(relayouts.length, 1, 'a height-only change keeps the layout');

  // The fold resizes the gallery on every frame of its motion and draws it through its own preview and settlement;
  // its notifications add no frame and no width read (a forced layout) to that motion.
  rail.classList.transitioning = true;
  let widthReads = 0;
  let width = 1400;
  Object.defineProperty(scrollEl, 'clientWidth', {
    configurable: true, get() { widthReads += 1; return width; }, set(value) { width = value; },
  });
  for (let drained = 0; frames.length && drained < 20; drained += 1) frames.shift()();
  assert.equal(frames.length, 0, 'the gallery is idle when the fold starts');
  const framesBeforeFold = frames.length;
  deliver();
  deliver();
  assert.equal(frames.length, framesBeforeFold, 'a notification during the fold schedules no frame');
  assert.equal(widthReads, 0, 'a notification during the fold reads no width');
  assert.equal(relayouts.length, 1, 'the artist-tree fold redraws through its own preview and settlement');
  rail.classList.transitioning = false;

  scrollEl.clientWidth = 0;
  deliver();
  frames.shift()();
  assert.equal(relayouts.length, 1, 'a hidden gallery keeps its layout');

  grid.destroy?.();
  assert.deepEqual(observers[0].observed, [], 'teardown stops following the width');
});

// A burst of size notifications (DevTools docking, a window drag, a phone's URL bar showing and hiding) costs one
// frame, and that frame reads no loaded artist while the width is unchanged, whatever the number of artists.
test('BI gallery size notifications share one frame that reads no artist while the width is unchanged', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const notificationBurst = async (artistCount) => {
    const { context, scrollEl } = createRuntimeContext();
    let observer = null;
    context.ResizeObserver = class {
      constructor(callback) { this.callback = callback; observer = this; }
      observe() {}
      disconnect() {}
    };
    const counter = createInteractionCounter();
    const frames = [];
    context.scheduleBrowserAnimationFrame = (callback) => { counter.count('animationFrames'); frames.push(callback); return frames.length; };
    context.fetch = () => { counter.count('requests'); return Promise.resolve(); };
    const grid = vm.runInContext('new VirtualArtistGrid()', context);
    grid.sections = Array.from({ length: artistCount }, (_, index) => ({
      kind: 'artist', sectionKey: `all:Artist ${index}:${index}`, sectionType: 'all',
      group: { artist: `Artist ${index}`, albums: [{ key: `album-${index}`, name: `Album ${index}`, tracks: [] }] },
    }));
    scrollEl.clientWidth = 1240;
    grid.recalculate();
    grid.sections = countedCollection(grid.sections, counter);
    const result = await counter.measure(() => {
      for (let notification = 0; notification < 8; notification += 1) observer.callback([{ target: scrollEl }]);
      while (frames.length) frames.shift()();
    });
    grid.destroy();
    return result;
  };
  await measureScalePair({
    id: 'js:runtime/virtual-artist-grid.js#VirtualArtistGrid.constructor#2',
    small: 20,
    large: 14000,
    run: notificationBurst,
    budgets: { itemsVisited: 0, animationFrames: 1, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('row height reconciliation retains the laid-out column geometry', () => {
  {
    const { scrollEl, section, virtualGrid } = createResponsiveGalleryScenario(100, 1104, 60);
    scrollEl.clientWidth = 1240;
    virtualGrid.recalculate();
    assert.equal(virtualGrid.columns, 5);
    // A width change whose resize frame has not run yet belongs to that frame, not to a height measurement.
    scrollEl.clientWidth = 1104;
    const trackWidth = virtualGrid.cardTrackWidth;
    const geometryKey = section.rowGeometryKey;
    const measuredHeight = 351;
    const row = createMeasuredRow(section.sectionKey, 0, { rowHeight: measuredHeight });
    const originalQuery = virtualGrid.containerEl.querySelectorAll.bind(virtualGrid.containerEl);
    virtualGrid.containerEl.querySelectorAll = (selector) => (
      selector === '.album-row[data-section-key][data-block-index]' ? [row] : originalQuery(selector)
    );
    virtualGrid.render = () => {};
    virtualGrid.measureRenderedRows();
    assert.equal(virtualGrid.columns, 5, 'Measuring height must not choose new columns');
    assert.equal(virtualGrid.cardTrackWidth, trackWidth);
    assert.equal(section.rowGeometryKey, geometryKey);
    assert.equal(section.blockHeights[0], measuredHeight, 'Measured height must survive reconciliation');
  }
});

test('Artist Tree settlement restores the same visible album after reflow virtualizes its old row', () => {
  const { context, scrollEl, section, virtualGrid } = createResponsiveGalleryScenario(100, 1104, 60);
  const anchorIndex = 28;
  const album = section.group.albums[anchorIndex];
  const sectionKey = virtualGrid.getRenderedSectionKey(section);
  const anchorTop = () => section.top + virtualGrid.sectionHeaderHeight
    + section.blockOffsets[Math.floor(anchorIndex / virtualGrid.columns)] - scrollEl.scrollTop;
  const renderVisibleAnchor = () => {
    const top = anchorTop();
    context.__albumTitleButtons = top + 200 > 0 && top < scrollEl.clientHeight
      ? [context.createAlbumTitleButton('reflow-anchor', { top, bottom: top + 200 },
        sectionKey, album.name, String(album.year || ''))]
      : [];
    for (const trigger of context.__albumTitleButtons) {
      trigger.getBoundingClientRect = () => ({ top: anchorTop(), bottom: anchorTop() + 200 });
    }
  };
  scrollEl.scrollTop = section.top + virtualGrid.sectionHeaderHeight + section.blockOffsets[7] - 40;
  renderVisibleAnchor();
  const beforeScroll = scrollEl.scrollTop;
  assert.equal(virtualGrid.columns, 4);
  assert.equal(virtualGrid.captureScrollAnchor().offsetTop, 40);
  virtualGrid.render = renderVisibleAnchor;
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  virtualGrid._resetScrollAfterMeasure = false;
  scrollEl.clientWidth = 1280;

  virtualGrid.onArtistTreeSettled();

  assert.equal(virtualGrid.columns, 5);
  assert.equal(context.__albumTitleButtons.length, 1, 'The original anchor must be mounted again');
  assert.equal(context.__albumTitleButtons[0].getBoundingClientRect().top, 40);
  assert.notEqual(scrollEl.scrollTop, beforeScroll, 'Reflow must adjust scroll rather than keep obsolete row coordinates');
});

test('Artist Tree settlement measures mounted rows before declaring the original anchor stable', () => {
  const { virtualGrid } = createResponsiveGalleryScenario(100, 1104, 60);
  const anchor = { albumKey: 'responsive-29', offsetTop: 40, scrollTop: 2400 };
  const calls = [];
  virtualGrid.stabilizeScrollAfterMeasurement = (candidate) => calls.push(['stabilize', candidate]);
  virtualGrid.render = () => calls.push(['render']);
  virtualGrid.measureRenderedRows = () => calls.push(['measure']);

  virtualGrid.stabilizeReflowAnchor(anchor);

  assert.deepEqual(calls, [
    ['stabilize', anchor],
    ['render'],
    ['measure'],
    ['stabilize', anchor],
  ]);
});

test('Artist Tree settlement keeps the semantic anchor captured before layout transition', () => {
  const { virtualGrid } = createResponsiveGalleryScenario(100, 1104, 60);
  const originalAnchor = { albumKey: 'responsive-29', offsetTop: 71.1875, scrollTop: 2718 };
  const shiftedAnchor = { albumKey: 'responsive-5', offsetTop: -328.125, scrollTop: 2718 };
  let visibleAnchor = originalAnchor;
  let settledAnchor = null;
  virtualGrid.captureScrollAnchor = () => visibleAnchor;
  virtualGrid.applyArtistTreeSettlement = (_resizeOptions, anchor) => { settledAnchor = anchor; };

  assert.equal(typeof virtualGrid.onArtistTreeToggleStarting, 'function');
  virtualGrid.onArtistTreeToggleStarting();
  visibleAnchor = shiftedAnchor;
  virtualGrid.onArtistTreeSettled();

  assert.equal(settledAnchor, originalAnchor);
});

test('Artist Tree reflow anchors the first visible artwork instead of metadata from the prior card', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const metadataOnly = context.createAlbumTitleButton(
    'metadata-only',
    { top: -80, bottom: -60 },
    'artist:all:Previous Artist:0',
  );
  const visibleArtwork = context.createAlbumTitleButton(
    'visible-artwork',
    { top: 71, bottom: 371 },
    'artist:all:Visible Artist:0',
  );
  const originalClosest = metadataOnly.closest?.bind(metadataOnly);
  metadataOnly.closest = selector => selector === '.album-card'
    ? { getBoundingClientRect: () => ({ top: -328, bottom: 56 }) }
    : originalClosest?.(selector);
  context.__albumTitleButtons = [metadataOnly, visibleArtwork];
  let settledAnchor = null;
  virtualGrid.applyArtistTreeSettlement = (_resizeOptions, anchor) => { settledAnchor = anchor; };

  virtualGrid.onArtistTreeToggleStarting();
  virtualGrid.onArtistTreeSettled();

  assert.equal(settledAnchor.albumKey, 'visible-artwork');
});

test('Artist Tree settlement preserves absolute restoration and pending scroll resets', () => {
  const { scrollEl, virtualGrid } = createResponsiveGalleryScenario(100, 1104, 60);
  virtualGrid.captureScrollAnchor = () => ({ scrollTop: 300, offsetTop: 40 });
  virtualGrid.restoreScrollAnchor = () => { throw new Error('Absolute restoration must own scroll'); };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.scheduleMeasureRows = () => {};
  virtualGrid._resetScrollAfterMeasure = false;
  virtualGrid._absoluteScrollRestore = {
    renderGeneration: virtualGrid._renderGeneration,
    scrollLeft: 12,
    scrollTop: 450,
  };
  scrollEl.clientWidth = 1280;
  virtualGrid.onArtistTreeSettled();
  assert.equal(scrollEl.scrollTop, 450);
  assert.equal(scrollEl.scrollLeft, 12);
  virtualGrid._resetScrollAfterMeasure = true;
  virtualGrid.onArtistTreeSettled();
  assert.equal(virtualGrid._resetScrollAfterMeasure, true, 'The scheduled measurement must retain reset ownership');
});

test('Artist Tree settlement leaves card sizing alone when every artist has only one incomplete row', () => {
  const { scrollEl, virtualGrid } = createResponsiveGalleryScenario(100, 1672, 3);
  const initialCardTrackWidth = virtualGrid.cardTrackWidth;

  scrollEl.clientWidth = 1928;
  virtualGrid.onResize({ artistTreeSettlement: true });

  assert.equal(virtualGrid.columns, 7);
  assert.equal(virtualGrid.cardTrackWidth, initialCardTrackWidth);
  assert.equal(initialCardTrackWidth, 240, 'cards keep the selected size instead of stretching');
});

test('fallback rows preserve the selected gallery scale track cap', () => {
  const scenario = createResponsiveGalleryScenario(125, 876);
  const {
    albums,
    context,
    virtualGrid,
  } = scenario;
  const markup = context.renderArtistGroupsMarkupFallback(
    [{
      artist: 'Responsive Artist',
      artist_display: 'Responsive Artist',
      albums,
    }],
    [],
    [],
    virtualGrid.columns,
    context.CARD_GALLERY_LAYOUT_CONFIG,
  );

  assert.deepEqual(
    {
      columns: virtualGrid.columns,
      galleryScalePercent: context.state.view.gallery_scale_percent,
      gridTemplate: extractFirstGridTemplate(markup),
    },
    {
      columns: 2,
      galleryScalePercent: 125,
      gridTemplate: 'repeat(2, minmax(0, 300px))',
    },
  );
});

test('rating stars explicitly stay on one line', () => {
  const starsRule = galleryCssSource.match(/\.stars\s*\{([^}]*)\}/)?.[1] || '';

  assert.match(
    starsRule,
    /flex-wrap\s*:\s*nowrap\s*;/,
    'the album-card stars rule must explicitly prevent responsive wrapping',
  );
});

test('rating row component derives star size and score reservation from its rendered content', () => {
  const ratingRowRule = galleryCssSource.match(/\.rating-row\s*\{([^}]*)\}/)?.[1] || '';
  const ratingReservationRule = galleryCssSource.match(/\.rating-row::after\s*\{([^}]*)\}/)?.[1] || '';
  const starsRule = galleryCssSource.match(/\.stars\s*\{([^}]*)\}/)?.[1] || '';
  const starRule = galleryCssSource.match(/\.star\s*\{([^}]*)\}/)?.[1] || '';

  assert.match(ratingRowRule, /--rating-star-interval-count\s*:\s*9\s*;/);
  assert.match(
    ratingRowRule,
    /grid-template-columns\s*:\s*minmax\(0,\s*1fr\)\s+max-content\s*;/,
    'the score column must measure its reference content instead of using a fixed screen dimension',
  );
  assert.match(ratingRowRule, /column-gap\s*:\s*0\.5em\s*;/);
  assert.doesNotMatch(
    ratingRowRule,
    /(?:grid-template-columns|column-gap)[^;]*(?:px|rem|vw|vh)\b/,
    'the responsive rating columns and gap must not depend on fixed viewport dimensions',
  );

  assert.match(ratingReservationRule, /content\s*:\s*["']10\/10["']\s*;/);
  assert.match(ratingReservationRule, /visibility\s*:\s*hidden\s*;/);
  assert.match(starsRule, /container-type\s*:\s*inline-size\s*;/);
  assert.match(
    starRule,
    /font-size\s*:\s*calc\(100cqi\s*\/\s*var\(--rating-star-interval-count\)\)\s*;/,
    'each star must scale from the live star-area width and the nine intervals between ten positions',
  );
  assert.doesNotMatch(
    starRule,
    /font-size[^;]*(?:px|rem|vw|vh|clamp)\b/,
    'star glyph sizing must not fall back to hardcoded screen-size bounds',
  );
});

test('artist search cards preserve mixed-source styling and hover actions', () => {
  const { context } = createRuntimeContext();
  context.state.view.query = 'Neal Morse';
  const markup = context.albumCardHtml({
    key: 'neal-morse::test', name: 'Test Album', album_artist: 'Neal Morse',
    root_provenance: { categories: ['main_library', 'hoard', 'new_arrivals'] }, tracks: [],
  });
  assert.match(markup, /data-library-sources="main hoard new_arrivals"/);
  assert.match(markup, /--library-source-gradient:conic-gradient/);
  assert.match(markup, /aria-label="Hoard"/);
  assert.match(markup, /aria-label="New Arrivals"/);
});

test('missing album card renders an accessible bottom-right small alert', () => {
  const { context } = createRuntimeContext();
  const markup = context.albumCardHtml({
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    album_artist: 'Transatlantic',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
    tracks: [],
  });

  const coverStart = markup.indexOf('class="album-card__artbox-trigger album-open-trigger cover"');
  const coverEnd = markup.indexOf('</button>', coverStart);
  const coverMarkup = markup.slice(coverStart, coverEnd);
  assert.match(coverMarkup, /class="small-alert small-alert--error"/);
  assert.match(coverMarkup, /class="small-alert__icon"/);
  assert.match(coverMarkup, /class="small-alert__text">Files missing<\/span>/);
  assert.match(coverMarkup, /class="album-artbox__missing-mark"/);
  assert.doesNotMatch(coverMarkup, /No cover art/);
  assert.match(markup, /aria-label="Open SMPTe - The Roine Stolt Mixes tracklist\. Files missing"/);
  assert.match(coverMarkup, /role="status" aria-label="Files missing"/);
  assert.doesNotMatch(coverMarkup, /role="status" tabindex=/);
});

test('present album without cover art uses the crossed-disc placeholder without a missing alert', () => {
  const { context } = createRuntimeContext();
  const markup = context.albumCardHtml({
    key: 'present-album-without-art',
    name: 'Present Album Without Art',
    album_artist: 'Example Artist',
    inventory_status: 'present',
    tracks: [{ title: 'A Track' }],
  });

  const coverStart = markup.indexOf('class="album-card__artbox-trigger album-open-trigger cover"');
  const coverEnd = markup.indexOf('</button>', coverStart);
  const coverMarkup = markup.slice(coverStart, coverEnd);
  assert.match(coverMarkup, /class="album-artbox album-artbox--empty"/);
  assert.match(coverMarkup, /class="album-artbox__missing-mark"/);
  assert.match(coverMarkup, /album-artbox__missing-disc/);
  assert.match(coverMarkup, /album-artbox__missing-groove/);
  assert.match(coverMarkup, /album-artbox__missing-slash/);
  assert.doesNotMatch(coverMarkup, /No cover art/);
  assert.doesNotMatch(coverMarkup, /small-alert/);
  assert.doesNotMatch(markup, /Files missing/);
});

test('missing album inventory state invalidates a retained gallery card', () => {
  const { context } = createRuntimeContext();
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    album_artist: 'Transatlantic',
    tracks: [],
  };

  const presentKey = context.getAlbumCardRenderKey(album);
  const missingKey = context.getAlbumCardRenderKey({
    ...album,
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
  });

  assert.notEqual(
    presentKey,
    missingKey,
    'the reconciler must be able to replace a retained normal card with its missing tombstone',
  );
});

test('picture-only rows cover a partial viewport row immediately after switching from cards', () => {
  const { context } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  grid.render = () => {};
  grid.primeVisibleCoverImages = () => {};
  const groups = [{ artist: 'Artist', albums: Array.from({ length: 32 }, (_, i) => ({ key: `album-${i}`, name: `Album ${i}`, album_artist: 'Artist', tracks: [] })) }];
  context.state.gallery.mainState = context.createGalleryMainState({ view: 'cards' });
  grid.setGroups([], [], groups);
  let section = grid.sections[0];
  section.blockHeights.fill(420);
  section.measuredBlockKeys = section.blockMeasureKeys.slice();
  context.state.gallery.mainState.view = 'covers';
  grid.setGroups([], [], groups);
  section = grid.sections[0];
  assert.equal(section.blockHeights[0], grid.cardTrackWidth);
  assert.equal(section.measuredBlockKeys[0], '');
  const viewportBottom = grid.sectionHeaderHeight + 2 * (grid.cardTrackWidth + grid.rowGap) + 50;
  const range = grid.getVisibleBlockRange(section, 0, viewportBottom);
  assert.equal(range.lastIndex, 2, 'the partly visible third row must be mounted');
  const height = grid.totalHeight;
  grid.recalculate();
  assert.equal(grid.totalHeight, height, 'unchanged geometry must remain stable');
  context.state.view.gallery_scale_percent = 110;
  grid.recalculate();
  assert.equal(section.blockHeights[0], grid.cardTrackWidth, 'resizing without changing columns must update row geometry');
});

test('hidden gallery resize preserves the last visible Covers geometry', () => {
  const { context, scrollEl } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  grid.render = () => {};
  grid.primeVisibleCoverImages = () => {};
  context.state.gallery.mainState = context.createGalleryMainState({ view: 'covers' });
  grid.setGroups([], [], [{
    artist: 'Hidden Covers Artist',
    albums: Array.from({ length: 6 }, (_, index) => ({
      key: `hidden-cover-${index}`,
      name: `Hidden Cover ${index}`,
      album_artist: 'Hidden Covers Artist',
      tracks: [],
    })),
  }]);
  const section = grid.sections[0];
  section.blockHeights[0] = 111;
  const visibleGeometryKey = section.rowGeometryKey;
  scrollEl.clientWidth = 0;
  scrollEl.clientHeight = 0;
  scrollEl.getBoundingClientRect = () => ({ width: 0, height: 0 });

  grid.recalculate();

  assert.equal(section.blockHeights[0], 111);
  assert.equal(section.rowGeometryKey, visibleGeometryKey);
});

test('hidden gallery defers mounted group updates until measurable geometry returns', () => {
  const { context, scrollEl } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  grid.primeVisibleCoverImages = () => {};
  const visibleRect = scrollEl.getBoundingClientRect;
  const group = artist => ({
    artist,
    albums: [{ key: `${artist}-album`, name: `${artist} Album`, album_artist: artist, tracks: [] }],
  });
  grid.setGroups([], [], [group('Before')]);

  scrollEl.getBoundingClientRect = () => ({ width: 0, height: 632 });
  grid.setGroups([], [], [group('After')], {
    preserveScroll: true,
    preserveMountedGalleryChildren: true,
  });

  assert.equal(grid.sections[0].group.artist, 'Before');
  assert.equal(grid._deferredSetGroups.fallbackGroups[0].artist, 'After');

  scrollEl.getBoundingClientRect = visibleRect;
  grid.onResize();

  assert.equal(grid._deferredSetGroups, null);
  assert.equal(grid.sections[0].group.artist, 'After');
  assert.ok(grid.sections[0].blockHeights.length > 0);
});

test('combining selected family artists preserves their albums and reports one display group', () => {
  const { context, containerEl } = createRuntimeContext();
  const primary = { artist: 'Neal Morse', albums: [{ key: 'neal', name: 'Solo', album_artist: 'Neal Morse', tracks: [] }] };
  const family = { artist: 'Neal Morse & The Resonance', albums: [{ key: 'resonance', name: 'Resonance', album_artist: 'Neal Morse & The Resonance', tracks: [] }] };
  context.state.view.selected_artist = primary.artist;
  context.state.view.primary_artist_groups = [primary];
  context.state.view.family_artist_groups = [family];
  context.state.gallery.mainState = context.createGalleryMainState({ familyArtists: [primary.artist, family.artist] });
  context.buildSelectedArtistDisplayGroups = (primaryGroups, familyGroups) => ({ primaryGroups: primaryGroups.map(group => ({ ...group, artist_display: 'Neal Morse / Resonance', albums: [...group.albums, ...familyGroups.flatMap(item => item.albums)] })), familyGroups: [] });
  context.renderArtistGroups();
  assert.match(containerEl.innerHTML, /Resonance/);
  const model = context.getFilteredGalleryMainModel();
  assert.equal(model.totals.artistCount, 1);
  assert.equal(model.totals.albumCount, 2);
  context.state.gallery.mainState.familyArtists = [primary.artist];
  context.renderArtistGroups();
  assert.equal(context.getFilteredGalleryMainModel().totals.albumCount, 1, 'combining must not reintroduce deselected albums');
});

test('family-only selection renders albums from the same scoped cache as the family panel', () => {
  const { context, containerEl } = createRuntimeContext();
  const primary = { artist: 'Devin Townsend', albums: [{ key: 'devin', name: 'Solo', album_artist: 'Devin Townsend', tracks: [] }] };
  const family = { artist: 'Casualties of Cool', albums: [{ key: 'cool', name: 'Casualties of Cool', album_artist: 'Casualties of Cool', tracks: [] }] };
  Object.assign(context.state.view, { selected_artist: primary.artist, query: 'devin', related_artists: [family.artist], primary_artist_groups: [primary], family_artist_groups: [], artist_groups: [primary] });
  Object.assign(context.state.gallery, { relatedFilterBaseArtist: primary.artist, relatedFilterBaseQuery: 'devin', relatedFilterBasePrimaryGroups: [primary], relatedFilterBaseFamilyGroups: [family] });
  context.state.gallery.mainState = context.createGalleryMainState({ familyArtists: [family.artist], familySelectionExplicit: true });
  context.renderArtistGroups();
  assert.match(containerEl.innerHTML, /Casualties of Cool/);
  assert.equal(context.getFilteredGalleryMainModel().totals.albumCount, 1);
  assert.equal(context.getFilteredGalleryMainModel().groups[0].artist, family.artist);
});

test('family information button survives forced render through pointerup and click', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const frames = [];
  context.scheduleBrowserAnimationFrame = callback => {
    frames.push(callback);
    return frames.length;
  };
  const infoButton = { dataset: { artistInfoTrigger: '1', artist: 'Neal Morse' } };
  let mountedButton = infoButton;
  let patchCount = 0;
  virtualGrid.patchRenderedSections = () => {
    mountedButton = { ...infoButton };
    patchCount += 1;
  };
  virtualGrid.scheduleMeasureRows = () => {};
  virtualGrid.sections = [];
  virtualGrid.totalHeight = 0;
  virtualGrid.onPointerDown({
    pointerId: 73,
    target: {
      closest(selector) {
        return selector.includes('.family-artist-header [data-artist-info-trigger]')
          ? infoButton : null;
      },
    },
  });
  virtualGrid.render(true);
  assert.strictEqual(mountedButton, infoButton, 'forced render must retain the pressed family info button');
  context.document.dispatchEvent({ type: 'pointerup', pointerId: 73 });
  assert.strictEqual(mountedButton, infoButton, 'pointerup must retain the original click target');
  let clickedButton = null;
  context.document.addEventListener('click', event => { clickedButton = event.target; });
  context.document.dispatchEvent({ type: 'click', target: mountedButton });
  assert.strictEqual(clickedButton, infoButton, 'click must reach the original family info button');
  assert.equal(patchCount, 0);
  frames.shift()();
  assert.equal(patchCount, 1, 'deferred render must resume after the click');
  assert.notStrictEqual(mountedButton, infoButton);
  virtualGrid.destroy();
});

for (const mobile of [true, false]) {
  test(`leaving mobile Home restores gallery width before ${mobile ? 'search' : 'wide-tablet'} rendering`, () => {
    const { context, scrollEl } = createRuntimeContext();
    context.URL = URL;
    context.window.location = { href: 'https://albumhaven.test/?artist=Northlight' };
    context.document.querySelector = () => null;
    context.showMobileGalleryPinchHint = () => {};
    const grid = vm.runInContext('virtualGrid', context);
    const home = { hidden: false };
    let galleryVisible = false;
    const main = { classList: { toggle(name, enabled) {
      assert.equal(name, 'has-mobile-home');
      galleryVisible = !enabled;
    } } };
    const originalGetById = context.document.getElementById;
    context.document.getElementById = id => id === 'mobile-home' ? home
      : id === 'shell-main-surface' ? main : originalGetById(id);
    Object.defineProperty(scrollEl, 'clientWidth', { get: () => galleryVisible ? 980 : 0 });
    context.usesMobilePageLayout = () => mobile;
    context.state.view.selected_artist = 'Northlight';
    context.state.view.primary_artist_groups = [{ artist: 'Northlight', albums: [
      { key: 'quiet-hours', name: 'The Quiet Hours', album_artist: 'Northlight', tracks: [] },
    ] }];
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'mobile-home.js'), 'utf8'), context);

    context.renderArtistGroups();

    assert.equal(home.hidden, true, 'Home must yield the shared gallery before it measures its container');
    assert.ok(grid.cardTrackWidth > 200, `expected a readable card, received ${grid.cardTrackWidth}px`);
  });
}

test('startup preview cards survive layout events until an authoritative virtual model takes ownership', () => {
  const { context, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const preview = virtualGrid.createRenderedSectionNode({
    key: 'startup-preview',
    html: '<section data-startup-preview-section="1"><section class="album-card" data-startup-preview-card="1">Album</section></section>',
  });
  containerEl.appendChild(preview);
  assert.equal(virtualGrid._renderGeneration, 0);

  virtualGrid.onArtistTreeSettled();
  assert.equal(containerEl.children[0], preview, 'Opening Artist Tree must retain the server-rendered preview');
  virtualGrid.onResize();
  assert.equal(containerEl.children[0], preview, 'Resizing before hydration must retain the same preview nodes');

  virtualGrid.setGroups([], [], []);
  assert.ok(virtualGrid._renderGeneration > 0);
  assert.equal(containerEl.children.length, 0, 'An authoritative empty result must clear the old preview');
});

function musicBrainzArtistGroup(overrides = {}) {
  return {
    artist: 'Axxis',
    artist_display: 'Axxis',
    albums: [{
      key: 'axxiskingdom-of-the-night',
      name: 'Kingdom of the Night',
      album_artist: 'Axxis',
      tracks: [],
    }],
    ...overrides,
  };
}

function assertArtistProblemHeader(markup) {
  const infoAt = markup.indexOf('data-artist-info-trigger="1"');
  const infoEndAt = markup.indexOf('</button>', infoAt);
  const alertAt = markup.indexOf('small-alert small-alert--warning');
  const lineAt = markup.indexOf('gallery-divider__line', alertAt);
  assert.ok(infoAt >= 0 && infoAt < infoEndAt && infoEndAt < alertAt && alertAt < lineAt,
    'the shared alert must follow the existing info action and move only the separator line');
  assert.match(markup, /data-open-musicbrainz-artist-problem="artist-problem-19"/);
  assert.match(markup, /MBID: Multiple matches/);
  assert.doesNotMatch(markup, /ui-metadata-pill|Russia|Heavy Metal|Genre unavailable/i);
}

test('virtual and fallback artist-header paths render the same exact active identity problem', () => {
  const { context } = createRuntimeContext();
  const group = musicBrainzArtistGroup({
    artist_musicbrainz: { country: 'Germany', genres: ['Heavy Metal'] },
    artist_musicbrainz_problem: {
      occurrence_id: 'artist-problem-19',
      label: 'MBID: Multiple matches',
    },
  });

  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.setGroups([], [], [group]);
  const section = virtualGrid.sections.find((candidate) => candidate.group);
  assert.ok(section, 'the virtual path must expose its artist section');
  assertArtistProblemHeader(virtualGrid.renderSection(section, 0, Number.MAX_SAFE_INTEGER));

  for (const [primary, family, fallback] of [
    [[group], [], []],
    [[], [group], []],
    [[], [], [group]],
  ]) {
    const markup = context.renderArtistGroupsMarkupFallback(
      primary, family, fallback, 1, context.CARD_GALLERY_LAYOUT_CONFIG,
    );
    assertArtistProblemHeader(markup);
  }
});

test('virtual and fallback headers keep pending distinct and matched artists alert-free', () => {
  const { context } = createRuntimeContext();
  const pending = musicBrainzArtistGroup({ artist_musicbrainz_state: 'pending' });
  const matched = musicBrainzArtistGroup({
    artist: 'Matched Artist', artist_display: 'Matched Artist',
    artist_musicbrainz: { country: 'Germany', genres: ['Heavy Metal'] },
  });
  const virtualGrid = vm.runInContext('virtualGrid', context);

  virtualGrid.setGroups([], [], [pending]);
  const pendingSection = virtualGrid.sections.find((candidate) => candidate.group);
  const virtualPending = virtualGrid.renderSection(pendingSection, 0, Number.MAX_SAFE_INTEGER);
  const fallbackPending = context.renderArtistGroupsMarkupFallback(
    [], [], [pending], 1, context.CARD_GALLERY_LAYOUT_CONFIG,
  );
  for (const markup of [virtualPending, fallbackPending]) {
    assert.match(markup, /artist-musicbrainz-pending/);
    assert.match(markup, /aria-label="Metadata pending">Metadata pending</);
    assert.doesNotMatch(markup, /MusicBrainz: Metadata pending/);
    assert.equal((markup.match(/data-pending-dot/g) || []).length, 3);
    assert.doesNotMatch(markup, /small-alert--(?:warning|error)|ui-metadata-pill/);
  }

  const matchedMarkup = context.renderArtistGroupsMarkupFallback(
    [], [], [matched], 1, context.CARD_GALLERY_LAYOUT_CONFIG,
  );
  assert.doesNotMatch(matchedMarkup, /small-alert|artist-musicbrainz-pending|ui-metadata-pill/);
});

test('artist enrichment does not alter unrelated GalleryCard markup', () => {
  const { context } = createRuntimeContext();
  const album = {
    key: 'unchanged-card', name: 'Unchanged Card', album_artist: 'Axxis', tracks: [],
  };
  const baseline = context.albumCardHtml(album);
  const enriched = context.albumCardHtml({
    ...album,
    artist_musicbrainz: { country: 'Germany', genres: ['Heavy Metal'] },
  });
  assert.equal(enriched, baseline);
  assert.doesNotMatch(enriched, /ui-metadata-pill|artist-musicbrainz-pending|small-alert/);
});

test('virtual artist sections model the rendered 32px header and 10px bottom margin', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);

  virtualGrid.recalculate();

  assert.equal(virtualGrid.sectionHeaderHeight, 42);
});

test('a prepended artist reuses a measured row height for matching card geometry', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const group = artist => ({
    artist,
    albums: [{ key: `${artist}-album`, name: `${artist} Album`, album_artist: artist, tracks: [] }],
  });
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  virtualGrid.setGroups([], [], [group('Existing')]);
  const existing = virtualGrid.sections[0];
  existing.blockHeights[0] = 394.875;
  existing.measuredBlockKeys[0] = existing.blockMeasureKeys[0];

  virtualGrid.setGroups([], [], [group('Prepended'), group('Existing')], { preserveScroll: true });

  const prepended = virtualGrid.sections.find(section => section.group?.artist === 'Prepended');
  assert.equal(prepended.blockHeights[0], 394.875);
});

test('recalculation replaces stale unmeasured row estimates before they mount', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const group = artist => ({
    artist,
    albums: [{ key: `${artist}-album`, name: `${artist} Album`, album_artist: artist, tracks: [] }],
  });
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  virtualGrid.setGroups([], [], [group('Offscreen'), group('Measured')]);

  const offscreen = virtualGrid.sections.find(section => section.group?.artist === 'Offscreen');
  const measured = virtualGrid.sections.find(section => section.group?.artist === 'Measured');
  offscreen.blockHeights[0] = 420;
  offscreen.measuredBlockKeys[0] = '';
  measured.blockHeights[0] = 394.875;
  measured.measuredBlockKeys[0] = measured.blockMeasureKeys[0];

  virtualGrid.recalculate({ preserveColumnGeometry: true });

  assert.equal(offscreen.blockHeights[0], 394.875);
});

test('scrollToArtist puts the first album row at the gallery top without applying artist filter', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  scrollEl.clientTop = 2;
  virtualGrid.setGroups([
    { artist: 'Alpha', albums: [{ key: 'alpha::one', name: 'One', tracks: [] }] },
    { artist: 'Beta', albums: [{ key: 'beta::two', name: 'Two', tracks: [] }] },
  ], [], null, {});
  let quantizedScrollTop = 0;
  Object.defineProperty(scrollEl, 'scrollTop', {
    configurable: true,
    get: () => quantizedScrollTop,
    set: value => { quantizedScrollTop = Math.round(Number(value)); },
  });
  const target = virtualGrid.sections.find((section) => section.group?.artist === 'Beta');
  const selectedArtistBefore = context.state.view.selected_artist;
  virtualGrid._scrollRestoreRaf = 73;
  virtualGrid._resetScrollAfterMeasure = true;
  containerEl.getBoundingClientRect = () => ({ top: -scrollEl.scrollTop });
  const renderedHeader = new context.HTMLElement();
  const renderedRows = new context.HTMLElement();
  renderedHeader.getAttribute = (name) => name === 'data-scroll-artist' ? 'Beta' : '';
  renderedHeader.parentElement = {
    querySelector: selector => (selector === '.artist-rows' ? renderedRows : null),
  };
  renderedRows.getBoundingClientRect = () => ({
    top: target.top + virtualGrid.sectionHeaderHeight - 24.25 - scrollEl.scrollTop,
  });
  const originalQuerySelectorAll = containerEl.querySelectorAll.bind(containerEl);
  containerEl.querySelectorAll = (selector) => (
    selector === '[data-scroll-artist]' ? [renderedHeader] : originalQuerySelectorAll(selector)
  );

  assert.equal(virtualGrid.scrollToArtist('Beta'), true);
  const requestedScrollTop = target.top + virtualGrid.sectionHeaderHeight - 26.25;
  const quantizationRemainder = Math.round(requestedScrollTop) - requestedScrollTop;
  assert.equal(scrollEl.scrollTop, Math.round(requestedScrollTop));
  assert.equal(containerEl.style.translate, `0 ${quantizationRemainder}px`);
  assert.equal(context.state.view.selected_artist, selectedArtistBefore);
  assert.equal(virtualGrid._scrollRestoreRaf, null);
  assert.equal(virtualGrid._resetScrollAfterMeasure, false);
  assert.equal(context.canceledBrowserAnimationFrames.includes(73), true);
});

test('scrollToArtist uses the absolute modeled offset when a previous virtual spacer is active', () => {
 const { context, scrollEl, containerEl } = createRuntimeContext();
 const virtualGrid = vm.runInContext('virtualGrid', context);
 virtualGrid.setGroups([
 { artist: 'Alpha', albums: [{ key: 'alpha::one', name: 'One', tracks: [] }] },
 { artist: 'Beta', albums: [{ key: 'beta::two', name: 'Two', tracks: [] }] },
 ], [], null, {});
 const target = virtualGrid.sections.find(section => section.group?.artist === 'Beta');
  const previousVirtualSpacer = 2400;
  scrollEl.scrollTop = previousVirtualSpacer + 300;
  containerEl.getBoundingClientRect = () => ({
    top: previousVirtualSpacer - scrollEl.scrollTop,
  });
 containerEl.querySelectorAll = () => [];

 assert.equal(virtualGrid.scrollToArtist('Beta'), true);
 assert.equal(scrollEl.scrollTop, target.top + virtualGrid.sectionHeaderHeight);
});

test('gallery cover activation schedules visible images before overscan images', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const image = (id, priority) => {
    const element = new context.HTMLImageElement();
    element.id = id;
    element.setAttribute('data-gallery-cover-src', `/cover/${id}`);
    element.setAttribute('data-gallery-cover-priority', priority);
    return element;
  };
  const images = [
    image('near-above', 'near'),
    image('visible-first', 'visible'),
    image('near-below', 'near'),
    image('visible-second', 'visible'),
  ];

  virtualGrid.activateGalleryCoverImages({
    querySelectorAll(selector) {
      if (selector === '[data-metadata-pill-list]:not([data-metadata-pill-fit])' || selector.startsWith('.gallery-card__genre ')) return [];
      if (selector === '.album-card[data-gallery-display="cards"] .gallery-card-info--edition .album-title-button') return [];
      assert.equal(selector, 'img[data-gallery-cover-src]');
      return images;
    },
  });

  assert.deepEqual(
    context.galleryCoverSchedulerEnqueues.map(({ productionUrl }) => productionUrl),
    [
      '/cover/visible-first',
      '/cover/visible-second',
      '/cover/near-above',
      '/cover/near-below',
    ],
  );
});

test('gallery cover activation shows a cover the startup preview decoded and still stores it', () => {
  const { context } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const decoded = new Map([['/cover/preview', 'http://127.0.0.1/cover/preview']]);
  const released = [];
  context.takeStartupDecodedGalleryCover = (url) => {
    const displayUrl = decoded.get(url) || '';
    decoded.delete(url);
    return displayUrl;
  };
  context.releaseStartupDecodedGalleryCovers = () => released.push(true);
  const image = (id) => {
    const element = new context.HTMLImageElement();
    element.setAttribute('data-gallery-cover-src', `/cover/${id}`);
    element.setAttribute('data-gallery-cover-priority', 'visible');
    return element;
  };
  const preview = image('preview');
  const other = image('other');

  virtualGrid.activateGalleryCoverImages({ querySelectorAll: (selector) => (selector.startsWith('img') ? [preview, other] : []) });

  assert.equal(preview.getAttribute('src'), 'http://127.0.0.1/cover/preview');
  assert.equal(preview.getAttribute('data-gallery-cover-src') || null, null);
  assert.equal(preview.getAttribute('data-gallery-cover-loading') || null, null);
  assert.equal(other.getAttribute('data-gallery-cover-loading'), '1');
  assert.deepEqual(
    context.galleryCoverSchedulerEnqueues.map(({ productionUrl, priority, image: target }) => [productionUrl, priority, Boolean(target)]),
    [['/cover/preview', 'background', false], ['/cover/other', 'visible', true]],
  );
  assert.deepEqual(released, [], 'only the gallery root releases the preview covers');
});

test('artist blocks place owned albums before a counted Featured On subsection', () => {
    const { context } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 2;
    const legacyOwned = { key: 'legacy-owned', name: 'Legacy owned' };
    const explicitOwned = { key: 'explicit-owned', name: 'Explicit owned', artist_relationship: 'owned' };
    const featured = { key: 'featured', name: 'Featured album', artist_relationship: 'featured' };
    const duplicateFeatured = {
        key: 'explicit-owned',
        name: 'Explicit owned',
        artist_relationship: 'featured',
    };
    const blocks = virtualGrid.getBlocksForSection({
        group: { albums: [legacyOwned, featured, duplicateFeatured, explicitOwned] },
    });
    assert.deepEqual(JSON.parse(JSON.stringify(blocks)), [
        { kind: 'row', albums: [legacyOwned, explicitOwned] },
        { kind: 'subheading', title: 'Featured On', count: 1, heading: 0 },
        { kind: 'row', albums: [featured] },
    ]);
});

test('a split release stays in the main discography instead of Featured On (Jordsjø / Breidablik)', () => {
    const { context } = createRuntimeContext();
    context.isGallerySplitAlbum = (album) => album.is_split_album === true;
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 3;
    const owned = { key: 'jordsjo::nattfiolen', name: 'Nattfiolen', artist_relationship: 'owned' };
    const split = { key: 'jordsjo / breidablik::kontraster', name: 'Kontraster', artist_relationship: 'featured', is_split_album: true };
    const guest = { key: 'va::guest', name: 'Guest spot', artist_relationship: 'featured' };
    const blocks = virtualGrid.getBlocksForSection({ group: { albums: [owned, split, guest] } });
    assert.deepEqual(JSON.parse(JSON.stringify(blocks)), [
        { kind: 'row', albums: [owned, split] },
        { kind: 'subheading', title: 'Featured On', count: 1, heading: 0 },
        { kind: 'row', albums: [guest] },
    ]);
});

test('Separate Split Albums gives each release type its own split section before Featured On', () => {
    const { context } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 3;
    const owned = { key: 'jordsjo::nattfiolen', name: 'Nattfiolen', type_key: 'studio', artist_relationship: 'owned' };
    const studioSplit = { key: 'jordsjo / breidablik::kontraster', name: 'Kontraster', type_key: 'studio', artist_relationship: 'featured', is_split_album: true };
    const compilationSplit = { key: 'jordsjo / breidablik::collected', name: 'Collected split', type_key: 'compilation', artist_relationship: 'owned', is_split_album: true };
    const guest = { key: 'va::guest', name: 'Guest spot', artist_relationship: 'featured' };
    const section = { group: { albums: [compilationSplit, owned, studioSplit, guest] } };
    context.state.gallery.mainState = { ...context.state.gallery.mainState, splitAlbums: 'separate' };
    assert.deepEqual(JSON.parse(JSON.stringify(virtualGrid.getBlocksForSection(section))), [
        { kind: 'subheading', title: 'Studio Albums', count: 1, heading: 0 },
        { kind: 'row', albums: [owned] },
        { kind: 'subheading', title: 'Studio Split', count: 1, heading: 1 },
        { kind: 'row', albums: [studioSplit] },
        { kind: 'subheading', title: 'Compilation Split', count: 1, heading: 2 },
        { kind: 'row', albums: [compilationSplit] },
        { kind: 'subheading', title: 'Featured On', count: 1, heading: 3 },
        { kind: 'row', albums: [guest] },
    ]);
    context.state.gallery.mainState = { ...context.state.gallery.mainState, splitAlbums: 'show' };
    assert.deepEqual(JSON.parse(JSON.stringify(virtualGrid.getBlocksForSection(section))), [
        { kind: 'row', albums: [compilationSplit, owned, studioSplit] },
        { kind: 'subheading', title: 'Featured On', count: 1, heading: 0 },
        { kind: 'row', albums: [guest] },
    ]);
});

test('an artist page orders its albums by the year they show; other lists keep the order they came in', () => {
    const { context } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 6;
    const album = (key, year, display_year) => ({ key, name: key, year, display_year, type_key: 'studio', artist_relationship: 'owned' });
    const albums = [album('retagged', 1980, '1996'), album('b-same', 1990), album('a-same', 1995, '1990'), album('reissue', 2009, '1974'), album('undated', '')];
    const order = () => virtualGrid.getBlocksForSection({ group: { albums } }).flatMap((block) => (block.albums || []).map((item) => item.key));
    context.state.view.selected_artist = 'Lantern Choir';
    assert.deepEqual([...order()], ['reissue', 'a-same', 'b-same', 'retagged', 'undated']);
    context.state.view.selected_artist = '';
    assert.deepEqual([...order()], albums.map((item) => item.key));
});

test('selected Hans Zimmer keeps joint owners and one chronological Featured On section', () => {
  const { context } = createRuntimeContext();
  const preferencePath = path.join(path.dirname(helperPath), 'gallery-display-preference-helpers.js');
  vm.runInContext(fs.readFileSync(preferencePath, 'utf8'), context, { filename: preferencePath });
  context.state.view.selected_artist = 'Hans Zimmer';
  context.state.gallery.combineSimilarArtistsByArtist = {};
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.columns = 2;
  const score = { key: 'score', name: 'Spirit', year: 2002, album_artist: 'Hans Zimmer', artist_relationship: 'owned' };
  const joint = { key: 'joint', name: 'Spirit', year: 2002, album_artist: 'Bryan Adams / Hans Zimmer', artist_relationship: 'owned' };
  const earlier = { key: 'guest-1989', name: 'Rain Man', year: 1989, album_artist: 'Various Artists', artist_relationship: 'featured' };
  const later = { key: 'guest-2020', name: 'Later soundtrack', year: 2020, album_artist: 'Composer A & Composer B', artist_relationship: 'featured' };
  const groups = context.buildDisplayGroups([{ artist: 'Hans Zimmer', albums: [score, later, joint, earlier] }]);
  assert.deepEqual(Array.from(groups, group => group.artist), ['Hans Zimmer']);
  const blocks = groups.flatMap(group => virtualGrid.getBlocksForSection({ group }));
  assert.deepEqual(JSON.parse(JSON.stringify(blocks)), [
    { kind: 'row', albums: [score, joint] },
    { kind: 'subheading', title: 'Featured On', count: 2, heading: 0 },
    { kind: 'row', albums: [earlier, later] },
  ]);
  assert.equal(joint.album_artist, 'Bryan Adams / Hans Zimmer');
});

test('artist blocks render a Featured On subsection for a featured-only artist', () => {
    const { context } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 3;
    const albums = [
        { key: 'guest-one', artist_relationship: 'featured' },
        { key: 'guest-two', artist_relationship: 'featured' },
    ];
    assert.deepEqual(JSON.parse(JSON.stringify(
        virtualGrid.getBlocksForSection({ group: { albums } }),
    )), [
        { kind: 'subheading', title: 'Featured On', count: 2, heading: 0 },
        { kind: 'row', albums },
    ]);
});

test('artist blocks omit Featured On when filtered albums contain no featured relationship', () => {
    const { context } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 2;
    const albums = [
        { key: 'owned-one', artist_relationship: 'owned' },
        { key: 'owned-two', artist_relationship: 'unexpected-value' },
    ];
    assert.deepEqual(JSON.parse(JSON.stringify(
        virtualGrid.getBlocksForSection({ group: { albums } }),
    )), [
        { kind: 'row', albums },
    ]);
});

test('Featured On subheading renders singular and plural album counts', () => {
  for (const [count, label] of [[1, '1 album'], [2, '2 albums']]) {
    const { context } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 3;
    const albums = Array.from({ length: count }, (_unused, index) => ({
      key: `featured-${index}`,
      artist_relationship: 'featured',
    }));
    const section = {
      kind: 'artist',
      sectionType: 'primary',
      sectionKey: 'artist:25-17',
      top: 0,
      group: { artist: '25/17', artist_display: '25/17', albums },
    };
    section.blocksData = virtualGrid.getBlocksForSection(section);
    section.blockOffsets = [0, virtualGrid.subsectionLabelHeight];
    section.blockHeights = [virtualGrid.subsectionLabelHeight, 200];
    section.blocksHeight = virtualGrid.subsectionLabelHeight + 200;
    const html = virtualGrid.renderSection(section, 0, Number.POSITIVE_INFINITY);
    assert.match(html, /artist-subsection-label/);
    assert.match(
      html,
      new RegExp(`Featured On[\\s\\S]*gallery-divider__line[\\s\\S]*artist-subsection-count[^>]*>${label}`),
    );
    assert.doesNotMatch(html, /artist-subsection-separator|>•</);
  }
  const subsectionRule = galleryCssSource.match(/\.artist-subsection-label,\s*\.subsection-label\s*\{([^}]*)\}/)?.[1] || '';
  assert.match(subsectionRule, /display\s*:\s*grid/);
  assert.match(
    subsectionRule,
    /grid-template-columns\s*:\s*max-content\s+minmax\(0,\s*1fr\)\s+max-content\s*;/,
  );
  assert.match(subsectionRule, /margin\s*:\s*2px\s+0\s+-2px\s+28px/);
  assert.match(subsectionRule, /font-size\s*:\s*0\.68rem/);
  assert.doesNotMatch(galleryCssSource, /\.artist-subsection-separator\s*\{/);
});

for (const rowGap of [14, 23]) {
  test(`virtual row spacers preserve modeled extent with ${rowGap}px flex gaps`, () => {
    const { context } = createRuntimeContext();
    const grid = vm.runInContext('virtualGrid', context);
    grid.rowGap = rowGap;
    grid.sectionHeaderHeight = 0;
    const height = 90;
    const section = {
      kind: 'artist', top: 0,
      blocksData: Array.from({ length: 5 }, () => ({})),
      blockHeights: Array(5).fill(height),
      blockOffsets: Array.from({ length: 5 }, (_, i) => i * (height + rowGap)),
      blocksHeight: 5 * height + 4 * rowGap,
    };
    const range = grid.getVisibleBlockRange(section, 2 * (height + rowGap), 3 * (height + rowGap) - 1);
    assert.equal(range.firstIndex, 2);
    assert.equal(range.lastIndex, 2);
    assert.equal(range.topSpacerHeight + rowGap, section.blockOffsets[2]);
    assert.equal(range.topSpacerHeight + rowGap + height + rowGap + range.bottomSpacerHeight, section.blocksHeight);
    const full = grid.getVisibleBlockRange(section, 0, section.blocksHeight);
    assert.equal(full.topSpacerHeight, 0);
    assert.equal(full.bottomSpacerHeight, 0);
  });
}

test('pagination group updates wait until an active touch gesture settles', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const renders = [];
  virtualGrid.render = () => {
    renders.push(scrollEl.scrollTop);
  };
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 900;
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.scrollTop = 932;
  scrollEl.dispatchEvent({ type: 'scroll' });

  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Deferred Artist', artist_display: 'Deferred Artist', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );

  assert.equal(virtualGrid._renderGeneration, 0);
  assert.equal(virtualGrid.sections.length, 0);
  assert.deepEqual(renders, []);

  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });
  const settle = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(typeof settle?.callback, 'function');
  settle.callback();

  assert.equal(virtualGrid._renderGeneration, 1);
  assert.equal(virtualGrid.sections[0]?.group?.artist, 'Deferred Artist');
  assert.deepEqual(renders, [932]);
});

test('background preserve-scroll group updates wait until an active touch gesture settles', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const renders = [];
  virtualGrid.render = () => { renders.push(scrollEl.scrollTop); };
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 1900;
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.scrollTop = 1948;
  scrollEl.dispatchEvent({ type: 'scroll' });

  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Background Refresh Artist', artist_display: 'Background Refresh Artist', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );

  assert.equal(virtualGrid._renderGeneration, 0);
  assert.equal(virtualGrid.sections.length, 0);
  assert.deepEqual(renders, []);

  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });
  const settle = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(typeof settle?.callback, 'function');
  settle.callback();

  assert.equal(virtualGrid._renderGeneration, 1);
  assert.equal(virtualGrid.sections[0]?.group?.artist, 'Background Refresh Artist');
  assert.deepEqual(renders, [1948]);
});

test('pagination group updates replay when touch release reaches the document', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 900;
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.scrollTop = 932;
  scrollEl.dispatchEvent({ type: 'scroll' });
  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Deferred Artist', artist_display: 'Deferred Artist', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );

  const gestureSettle = context.__scheduledBrowserTimeouts.at(-1);
  gestureSettle.callback();
  assert.equal(virtualGrid._renderGeneration, 0);

  context.document.dispatchEvent({ type: 'touchend', touches: [] });
  const releaseSettle = context.__scheduledBrowserTimeouts.at(-1);
  assert.notEqual(
    releaseSettle?.id,
    gestureSettle.id,
    'document-level touch release must schedule deferred continuation replay',
  );
  releaseSettle.callback();

  assert.equal(virtualGrid._renderGeneration, 1);
  assert.equal(virtualGrid.sections[0]?.group?.artist, 'Deferred Artist');
});

test('pagination group updates replay when the touched descendant detaches before release', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};
  const listeners = new Map();
  const touchTarget = {
    addEventListener(type, listener) {
      const current = listeners.get(type) || [];
      current.push(listener);
      listeners.set(type, current);
    },
    removeEventListener(type, listener) {
      const current = listeners.get(type) || [];
      listeners.set(type, current.filter(candidate => candidate !== listener));
    },
    dispatchEvent(event) {
      for (const listener of listeners.get(event?.type) || []) listener.call(this, event);
    },
  };

  scrollEl.scrollTop = 900;
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}], target: touchTarget });
  scrollEl.scrollTop = 932;
  scrollEl.dispatchEvent({ type: 'scroll' });
  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Detached Touch Artist', artist_display: 'Detached Touch Artist', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );

  const gestureSettle = context.__scheduledBrowserTimeouts.at(-1);
  gestureSettle.callback();
  assert.equal(virtualGrid._renderGeneration, 0);

  touchTarget.dispatchEvent({ type: 'touchend', touches: [] });
  const releaseSettle = context.__scheduledBrowserTimeouts.at(-1);
  assert.notEqual(
    releaseSettle?.id,
    gestureSettle.id,
    'the original touch target must release deferred work even after it leaves the document',
  );
  releaseSettle.callback();

  assert.equal(virtualGrid._renderGeneration, 1);
  assert.equal(virtualGrid.sections[0]?.group?.artist, 'Detached Touch Artist');
});

test('pagination group updates coalesce behind an active wheel scroll', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const renders = [];
  virtualGrid.render = () => {
    renders.push(scrollEl.scrollTop);
  };
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 1400;
  scrollEl.dispatchEvent({ type: 'wheel' });
  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Stale Page', artist_display: 'Stale Page', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );
  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Latest Page', artist_display: 'Latest Page', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );

  assert.equal(virtualGrid._renderGeneration, 0);
  assert.deepEqual(renders, []);

  const settle = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(typeof settle?.callback, 'function');
  settle.callback();

  assert.equal(virtualGrid._renderGeneration, 1);
  assert.equal(virtualGrid.sections[0]?.group?.artist, 'Latest Page');
  assert.deepEqual(renders, [1400]);
});

test('a deferred pagination update flushes after a touch that does not scroll', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Tap Deferred Artist', artist_display: 'Tap Deferred Artist', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );
  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });

  const settle = context.__scheduledBrowserTimeouts.at(-1);
  assert.equal(typeof settle?.callback, 'function');
  settle.callback();

  assert.equal(virtualGrid._renderGeneration, 1);
  assert.equal(virtualGrid.sections[0]?.group?.artist, 'Tap Deferred Artist');
});

test('an explicit absolute return bypasses pagination deferral', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.scrollTop = 1700;
  scrollEl.dispatchEvent({ type: 'wheel' });
  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Returned Artist', artist_display: 'Returned Artist', albums: [] }],
    {
      preserveScroll: true,
      preserveMountedGalleryChildren: true,
      preserveAbsoluteScroll: true,
      absoluteScrollPosition: { scrollLeft: 0, scrollTop: 4321 },
    },
  );

  assert.equal(virtualGrid._renderGeneration, 1);
  assert.equal(virtualGrid.sections[0]?.group?.artist, 'Returned Artist');
  assert.equal(scrollEl.scrollTop, 4321);
});

test('Artist Tree settlement waits for an active touch gesture final position', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const captured = [];
  const resized = [];
  virtualGrid.captureScrollAnchor = () => {
    captured.push(scrollEl.scrollTop);
    return { scrollTop: scrollEl.scrollTop };
  };
  virtualGrid.onResize = options => {
    resized.push(options);
  };
  virtualGrid.stabilizeScrollAfterMeasurement = () => {};
  virtualGrid.render = () => {};

  scrollEl.scrollTop = 2100;
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.scrollTop = 2164;
  scrollEl.dispatchEvent({ type: 'scroll' });
  virtualGrid.onArtistTreeSettled();

  assert.deepEqual(captured, []);
  assert.deepEqual(resized, []);

  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });
  context.__scheduledBrowserTimeouts.at(-1).callback();

  assert.deepEqual(captured, [2164]);
  assert.equal(resized.length, 1);
  assert.equal(resized[0]?.artistTreeSettlement, true);
});

test('Artist Tree settlement waits for wheel scrolling to settle', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const captured = [];
  virtualGrid.captureScrollAnchor = () => {
    captured.push(scrollEl.scrollTop);
    return null;
  };
  virtualGrid.onResize = () => {};
  virtualGrid.render = () => {};

  scrollEl.scrollTop = 3100;
  scrollEl.dispatchEvent({ type: 'wheel' });
  scrollEl.scrollTop = 3132;
  virtualGrid.onArtistTreeSettled();

  assert.deepEqual(captured, []);

  context.__scheduledBrowserTimeouts.at(-1).callback();

  assert.deepEqual(captured, [3132]);
});

test('deferred resize and Artist Tree settlement preserve the pre-reflow semantic anchor', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const calls = [];
  let visibleRelease = 'original-release';
  virtualGrid.captureScrollAnchor = () => {
    calls.push(`capture:${visibleRelease}`);
    return { albumKey: visibleRelease, scrollTop: scrollEl.scrollTop };
  };
  virtualGrid.recalculate = options => {
    calls.push(`recalculate:${options.artistTreeSettlement === true ? 'artist-tree' : 'generic'}`);
    if (options.artistTreeSettlement !== true) visibleRelease = 'shifted-release';
  };
  virtualGrid.render = () => { calls.push('render'); };
  virtualGrid.scheduleMeasureRows = () => { calls.push('measure'); };
  virtualGrid.stabilizeScrollAfterMeasurement = anchor => {
    calls.push(`stabilize:${anchor.albumKey}`);
  };

  scrollEl.scrollTop = 3600;
  scrollEl.dispatchEvent({ type: 'wheel' });
  virtualGrid.onResize();
  virtualGrid.onArtistTreeSettled();

  assert.deepEqual(calls, []);

  context.__scheduledBrowserTimeouts.at(-1).callback();

  assert.deepEqual(calls, [
    'capture:original-release',
    'recalculate:generic',
    'render',
    'measure',
    'recalculate:artist-tree',
    'render',
    'measure',
    'stabilize:original-release',
    'render',
    'stabilize:original-release',
  ]);
});

test('an immediate gallery render supersedes deferred Artist Tree settlement', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const captured = [];
  virtualGrid.captureScrollAnchor = () => {
    captured.push(scrollEl.scrollTop);
    return null;
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.dispatchEvent({ type: 'wheel' });
  virtualGrid.onArtistTreeSettled();
  assert.equal(virtualGrid._deferredArtistTreeSettlement, true);

  virtualGrid.setGroups([], [], [], { preserveScroll: false });
  assert.equal(virtualGrid._deferredArtistTreeSettlement, false);

  context.__scheduledBrowserTimeouts.at(-1).callback();
  assert.deepEqual(captured, []);
});

test('coalesced pagination and Artist Tree settlement retain the pre-regroup semantic anchor', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const captures = [];
  const resizedArtists = [];
  const stabilizedArtists = [];
  virtualGrid.captureScrollAnchor = () => {
    const artist = virtualGrid.sections[0]?.group?.artist || 'none';
    captures.push(artist);
    return { artist };
  };
  virtualGrid.onResize = () => {
    resizedArtists.push(virtualGrid.sections[0]?.group?.artist || 'none');
  };
  virtualGrid.stabilizeScrollAfterMeasurement = anchor => {
    stabilizedArtists.push(anchor.artist);
  };
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Viewed Artist', artist_display: 'Viewed Artist', albums: [] }],
    { preserveScroll: false },
  );
  captures.length = 0;

  scrollEl.dispatchEvent({ type: 'wheel' });
  virtualGrid.setGroups(
    [],
    [],
    [{ artist: 'Updated Artist', artist_display: 'Updated Artist', albums: [] }],
    { preserveScroll: true, preserveMountedGalleryChildren: true },
  );
  virtualGrid.onArtistTreeSettled();
  virtualGrid.onArtistTreeSettled();

  context.__scheduledBrowserTimeouts.at(-1).callback();

  assert.deepEqual(captures, ['Viewed Artist', 'Viewed Artist']);
  assert.deepEqual(resizedArtists, ['Updated Artist']);
  assert.deepEqual(stabilizedArtists, ['Viewed Artist', 'Viewed Artist']);
});

test('window resize waits for an active touch gesture final position', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const reflows = [];
  const captures = [];
  const stabilizations = [];
  let visibleArtist = 'Viewed Artist';
  virtualGrid.captureScrollAnchor = () => {
    captures.push(visibleArtist);
    return { artist: visibleArtist };
  };
  virtualGrid.recalculate = options => {
    reflows.push({ phase: 'recalculate', scrollTop: scrollEl.scrollTop, options });
    visibleArtist = 'Wrong Artist';
  };
  virtualGrid.render = () => {
    reflows.push({ phase: 'render', scrollTop: scrollEl.scrollTop });
  };
  virtualGrid.scheduleMeasureRows = () => {
    reflows.push({ phase: 'measure', scrollTop: scrollEl.scrollTop });
  };
  virtualGrid.stabilizeScrollAfterMeasurement = anchor => {
    stabilizations.push(anchor.artist);
    visibleArtist = anchor.artist;
  };

  scrollEl.scrollTop = 4100;
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}] });
  scrollEl.scrollTop = 4172;
  scrollEl.dispatchEvent({ type: 'scroll' });
  virtualGrid.onResize();

  assert.deepEqual(reflows, []);

  scrollEl.dispatchEvent({ type: 'touchend', touches: [] });
  context.__scheduledBrowserTimeouts.at(-1).callback();

  assert.deepEqual(reflows.map(reflow => reflow.phase), [
    'recalculate',
    'render',
    'measure',
    'render',
  ]);
  assert.deepEqual(reflows.map(reflow => reflow.scrollTop), [4172, 4172, 4172, 4172]);
  assert.deepEqual(captures, ['Viewed Artist']);
  assert.deepEqual(stabilizations, ['Viewed Artist', 'Viewed Artist']);
  assert.equal(visibleArtist, 'Viewed Artist');
});

test('an immediate gallery render supersedes deferred window resize', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  virtualGrid.render = () => {};
  virtualGrid.primeVisibleCoverImages = () => {};

  scrollEl.dispatchEvent({ type: 'wheel' });
  virtualGrid.onResize();
  assert.notEqual(virtualGrid._deferredResizeOptions, null);

  virtualGrid.setGroups([], [], [], { preserveScroll: false });

  assert.equal(virtualGrid._deferredResizeOptions, null);
});

test('row fallback restoration preserves fractional phase when scrollTop is quantized', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  let quantizedScrollTop = 5424;
  Object.defineProperty(scrollEl, 'scrollTop', {
    configurable: true,
    get: () => quantizedScrollTop,
    set: value => { quantizedScrollTop = Math.round(Number(value)); },
  });
  const row = new context.HTMLElement();
  row.getAttribute = name => ({
    'data-section-key': 'artist:fractional-row',
    'data-block-index': '7',
  })[name] || '';
  row.getBoundingClientRect = () => ({ top: 136, bottom: 336 });
  containerEl.querySelectorAll = selector => (
    selector === '.album-row[data-section-key][data-block-index]' ? [row] : []
  );

  virtualGrid.restoreScrollAnchor({
    sectionKey: 'artist:fractional-row',
    blockIndex: '7',
    offsetTop: 136.375,
    scrollLeft: 0,
    scrollTop: 5424,
  });

  assert.equal(scrollEl.scrollTop, 5424);
  assert.equal(containerEl.style.translate, '0 0.375px');
});

test('owned semantic anchor restoration does not become user scroll or paginate', () => {
  const { context, scrollEl, containerEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const pagination = [];
  context.loadPreviousRootGalleryPage = () => pagination.push('previous');
  context.loadNextRootGalleryPage = () => pagination.push('next');
  const row = new context.HTMLElement();
  row.getAttribute = name => ({
    'data-section-key': 'artist:owned-row',
    'data-block-index': '2',
  })[name] || '';
  row.getBoundingClientRect = () => ({ top: 136, bottom: 336 });
  containerEl.querySelectorAll = selector => (
    selector === '.album-row[data-section-key][data-block-index]' ? [row] : []
  );

  virtualGrid.restoreOwnedScrollAnchor({
    sectionKey: 'artist:owned-row',
    blockIndex: '2',
    offsetTop: 100,
    scrollLeft: 0,
    scrollTop: 100,
  });
  scrollEl.dispatchEvent({ type: 'scroll', target: scrollEl });

  assert.equal(scrollEl.scrollTop, 36);
  assert.equal(virtualGrid.getUserScrollIntentGeneration(), 0);
  assert.deepEqual(pagination, []);
});

test('touch taps retain semantic anchor ownership until the gesture actually scrolls', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);

  assert.equal(virtualGrid.getUserScrollIntentGeneration(), 0);
  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}], target: scrollEl });
  scrollEl.dispatchEvent({ type: 'touchend', touches: [], target: scrollEl });
  assert.equal(virtualGrid.getUserScrollIntentGeneration(), 0);

  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}], target: scrollEl });
  scrollEl.scrollTop = 24;
  scrollEl.dispatchEvent({ type: 'scroll' });
  assert.equal(virtualGrid.getUserScrollIntentGeneration(), 1);
  scrollEl.scrollTop = 48;
  scrollEl.dispatchEvent({ type: 'scroll' });
  assert.equal(virtualGrid.getUserScrollIntentGeneration(), 2);
  scrollEl.dispatchEvent({ type: 'touchend', touches: [], target: scrollEl });
  scrollEl.scrollTop = 64;
  scrollEl.dispatchEvent({ type: 'scroll' });
  assert.equal(virtualGrid.getUserScrollIntentGeneration(), 3);
});

test('first touch scroll advances semantic ownership before it starts pagination', () => {
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const paginationOwnerGenerations = [];
  context.loadPreviousRootGalleryPage = () => {
    paginationOwnerGenerations.push(virtualGrid.getUserScrollIntentGeneration());
  };
  context.loadNextRootGalleryPage = () => {
    paginationOwnerGenerations.push(virtualGrid.getUserScrollIntentGeneration());
  };
  const frames = [];
  context.scheduleBrowserAnimationFrame = callback => frames.push(callback);

  scrollEl.dispatchEvent({ type: 'touchstart', touches: [{}], target: scrollEl });
  scrollEl.scrollTop = 24;
  scrollEl.dispatchEvent({ type: 'scroll' });
  // Pagination starts in the scroll's render frame, once its rows are drawn.
  assert.deepEqual(paginationOwnerGenerations, []);
  frames[virtualGrid._raf - 1]();

  assert.deepEqual(paginationOwnerGenerations, [1, 1]);
  scrollEl.dispatchEvent({ type: 'touchend', touches: [], target: scrollEl });
});

// Continuous mobile pinch uses the real virtual layout owner and its existing data order.
for (const mode of ['cards', 'covers']) {
  test(`mobile ${mode} pinch endpoint layouts left-pack full and partial rows without overflowing`, () => {
    const { context, scrollEl } = createRuntimeContext();
    const grid = vm.runInContext('virtualGrid', context);
    scrollEl.clientWidth = 390;
    const albums = Array.from({ length: 17 }, (_, index) => ({ key: `pinch-${index}`, name: `Album ${index}` }));
    grid.sections = [{ kind: 'artist', sectionKey: 'pinch-layout', group: { artist: 'Pinch Artist', albums } }];
    const preview = { mode, blocksByColumns: new Map(), headerHeights: new Map(), bodyHeights: new Map() };
    for (const columns of [1, 2, 3]) {
      const layout = grid.buildPinchLayout(columns, preview);
      assert.equal(layout.cards.size, albums.length);
      const rows = new Map();
      for (const point of layout.cards.values()) {
        assert.ok(point.x >= 0);
        assert.ok(point.x + point.width <= 386);
        assert.ok(point.width > 0 && point.height >= point.width);
        if (!rows.has(point.y)) rows.set(point.y, []);
        rows.get(point.y).push(point);
      }
      for (const points of rows.values()) {
        assert.ok(points.length <= columns);
        const left = Math.min(...points.map(point => point.x));
        assert.equal(left, 0, 'Every full or partial row starts at the left edge.');
      }
      assert.equal([...rows.keys()][0], grid.sectionHeaderHeight, 'No empty row is introduced before the first album.');
    }
  });

  for (const scrollTop of [0, 5400]) {
    test(`mobile ${mode} continuous draw keeps ${scrollTop ? 'the deep artwork midpoint' : 'the leading row'} anchored`, () => {
      const { context, scrollEl, containerEl } = createRuntimeContext();
      const grid = vm.runInContext('virtualGrid', context);
      scrollEl.clientWidth = 390;
      scrollEl.clientHeight = 640;
      scrollEl.scrollTop = scrollTop;
      const albums = Array.from({ length: 500 }, (_, index) => ({ key: `pinch-${index}`, name: `Album ${index}` }));
      grid.sections = [{ kind: 'artist', sectionKey: 'pinch-draw', group: { artist: 'Pinch Artist', albums } }];
      const sectionNode = { querySelector: () => null, querySelectorAll: () => [] };
      const preview = { mode, blocksByColumns: new Map(), headerHeights: new Map(), bodyHeights: new Map(), cards: new Map(),
        sections: new Map([['artist:pinch-draw', sectionNode]]),
        sectionByKey: new Map([['artist:pinch-draw', grid.sections[0]]]),
        anchor: { scrollTop, artworkFraction: .4, artworkInset: 0, artworkTrim: 0, offsetTop: 300 }, density: 3 };
      const layout = grid.buildPinchLayout(3, preview);
      const points = [...layout.cards.entries()];
      preview.anchorKey = points[scrollTop ? 90 : 0][0];
      for (const [key] of points.slice(scrollTop ? 85 : 0, scrollTop ? 105 : 20)) {
        const card = { style: {}, getBoundingClientRect() {
          const width = Number.parseFloat(this.style.width);
          const body = mode === 'cards' ? (width < 160 ? 108 : 72) + Number(key.match(/(\d+)$/)[1]) % 3 * 12 : 0;
          return { height: width + body };
        } };
        preview.cards.set(key, card);
      }
      containerEl.style = {};
      grid.primeVisibleCoverImages = () => {};
      grid._pinchPreview = preview;
      const originalCards = [...preview.cards.values()];
      let previousWidth = 0;
      for (const density of [3, 2.8, 2.5, 2.1, 1.8, 1.4, 1]) {
        preview.density = density;
        grid.drawPinchPreview(preview);
        if (density === 3) {
          grid.buildPinchLayout = () => { throw new Error('A warm preview frame rebuilt the full inventory.'); };
          grid.getBlocksForSection = () => { throw new Error('A warm preview frame regrouped the full inventory.'); };
        }
        const anchor = preview.cards.get(preview.anchorKey);
        const width = Number.parseFloat(anchor.style.width);
        assert.ok(width >= previousWidth);
        previousWidth = width;
        assert.deepEqual([...preview.cards.values()], originalCards, 'A draw must retain the native touched card nodes.');
        for (const card of preview.cards.values()) {
          const [x, y] = [card.style.left, card.style.top].map(Number.parseFloat);
          assert.ok(Number.isFinite(Number(x)) && Number.isFinite(Number(y)));
          assert.ok(Number(x) >= 0 && Number(x) + width <= 386 + .001);
        }
        const anchorY = Number.parseFloat(anchor.style.top);
        if (scrollTop) assert.ok(Math.abs(anchorY + width * .4 - scrollEl.scrollTop - 300) <= .001);
        else {
          assert.equal(scrollEl.scrollTop, 0);
          assert.equal(anchorY, grid.sectionHeaderHeight);
        }
        assert.equal(preview.cards.size, 20, 'A draw must retain the prepared card set. Bounded mounting is covered by preparePinchPreview tests.');
        assert.equal(
          grid.pinchContextLabelBottom(grid.sections.find(section => grid.getRenderedSectionKey(section) === 'artist:pinch-draw')),
          grid.sectionHeaderHeight,
          'Sticky context uses modeled pinch geometry instead of transformed DOM labels.',
        );
      }
    });
  }

  test(`mobile ${mode} pinch keeps context on the artist containing the anchored cover`, () => {
    const { context, scrollEl, containerEl } = createRuntimeContext();
    const grid = vm.runInContext('virtualGrid', context);
    scrollEl.clientWidth = 390;
    const artist = (sectionKey, name, count) => ({
      kind: 'artist', sectionKey, group: {
        artist: name,
        albums: Array.from({ length: count }, (_, index) => ({ key: `${sectionKey}-${index}`, name: `Album ${index}` })),
      },
    });
    grid.sections = [
      artist('before', 'Before', 3),
      artist('three-inches', '3 Inches of Blood', 7),
      artist('35007', '35007', 3),
      artist('third-world', '3rd World Electric', 3),
      artist('five-bridges', '5Bridges', 3),
    ];
    const sectionNodes = new Map(grid.sections.map(section => [
      `artist:${section.sectionKey}`,
      { querySelector: () => null, querySelectorAll: () => [] },
    ]));
    const preview = {
      mode, blocksByColumns: new Map(), headerHeights: new Map(), bodyHeights: new Map(), cards: new Map(),
      sections: sectionNodes,
      sectionByKey: new Map(grid.sections.map(section => [`artist:${section.sectionKey}`, section])),
      anchor: { scrollTop: 1000, artworkFraction: .5, artworkInset: 0, artworkTrim: 0, offsetTop: 100 },
      contentOffset: 2400, density: 3,
    };
    const initialLayout = grid.buildPinchLayout(3, preview);
    preview.anchorKey = [...initialLayout.cards.keys()]
      .filter(key => key.startsWith('artist:three-inches\u0000'))[6];
    initialLayout.cards.forEach((_point, key) => {
      preview.cards.set(key, { style: {}, getBoundingClientRect() {
        const width = Number.parseFloat(this.style.width);
        return { height: width + (mode === 'cards' ? 72 : 0) };
      } });
    });
    containerEl.style = {};
    grid.primeVisibleCoverImages = () => {};
    grid._pinchPreview = preview;

    for (const density of [3, 2.8, 2.5, 2.1, 1.8, 1.4, 1]) {
      preview.density = density;
      grid.drawPinchPreview(preview);
      const groups = grid.sections.map(section => ({
        artist: section.group.artist,
        albumCount: section.group.albums.length,
        labelBottom: grid.pinchContextLabelBottom(section),
      }));
      assert.equal(
        context.resolveGalleryBarContext({ scrollTop: scrollEl.scrollTop, groups }).artist,
        '3 Inches of Blood',
        `density ${density} must not select an artist below the anchored cover`,
      );
    }
  });
}

for (const mode of ['cards', 'covers']) {
  test(`mobile ${mode} pinch context ignores settled positions of artists that are not mounted`, () => {
    // Owner PINCH-01 (Sandbox1): pinching 3 Inches of Blood from 3 to 1 per row cycled the header through
    // 3rd World Electric ... 65daysofstatic. Only sections near the viewport are mounted during a pinch.
    const { context, scrollEl, containerEl } = createRuntimeContext();
    const grid = vm.runInContext('virtualGrid', context);
    scrollEl.clientWidth = 390;
    const artist = (sectionKey, name, count, top) => ({
      kind: 'artist', sectionKey, top, group: {
        artist: name,
        albums: Array.from({ length: count }, (_, index) => ({ key: `${sectionKey}-${index}`, name: `Album ${index}` })),
      },
    });
    grid.sections = [
      artist('before', 'Before', 3, 0),
      artist('three-inches', '3 Inches of Blood', 9, 300),
      artist('35007', '35007', 2, 1100),
      artist('third-world', '3rd World Electric', 1, 1450),
      artist('five-bridges', '5bridgeS', 1, 1700),
      artist('five-uus', "5uu's", 4, 1950),
      artist('sixty-five', '65daysofstatic', 8, 2400),
    ];
    const mounted = 'artist:three-inches';
    const preview = {
      mode, blocksByColumns: new Map(), headerHeights: new Map(), bodyHeights: new Map(), cards: new Map(),
      sections: new Map([[mounted, { querySelector: () => null, querySelectorAll: () => [] }]]),
      sectionByKey: new Map(grid.sections.map(section => [`artist:${section.sectionKey}`, section])),
      anchor: { scrollTop: 700, artworkFraction: .5, artworkInset: 0, artworkTrim: 0, offsetTop: 120 },
      contentOffset: 0, density: 3,
    };
    const initialLayout = grid.buildPinchLayout(3, preview);
    // The owner scrolls to the middle of 3 Inches of Blood: its label is already above the header line.
    preview.anchorKey = [...initialLayout.cards.keys()].filter(key => key.startsWith(`${mounted} `))[7];
    initialLayout.cards.forEach((_point, key) => {
      if (!key.startsWith(`${mounted} `)) return;
      preview.cards.set(key, { style: {}, getBoundingClientRect() {
        const width = Number.parseFloat(this.style.width);
        return { height: width + (mode === 'cards' ? 72 : 0) };
      } });
    });
    containerEl.style = {};
    grid.primeVisibleCoverImages = () => {};
    grid._pinchPreview = preview;

    for (const density of [3, 2.6, 2.2, 1.9, 1.5, 1.2, 1]) {
      preview.density = density;
      grid.drawPinchPreview(preview);
      const groups = grid.sections.map(section => ({
        artist: section.group.artist,
        albumCount: section.group.albums.length,
        labelBottom: grid.pinchContextLabelBottom(section),
      }));
      assert.ok(groups.every(group => Number.isFinite(group.labelBottom)), 'every artist label is modeled, mounted or not');
      assert.equal(
        context.resolveGalleryBarContext({ scrollTop: scrollEl.scrollTop, groups }).artist,
        '3 Inches of Blood',
        `density ${density}: the header must stay on the artist whose covers fill the screen`,
      );
    }
    // The previous rule (settled tops for unmounted artists) picks an artist below the covers at full zoom.
    const legacy = grid.sections.map(section => ({
      artist: section.group.artist, albumCount: section.group.albums.length,
      labelBottom: `artist:${section.sectionKey}` === mounted ? grid.pinchContextLabelBottom(section)
        : section.top + grid.sectionHeaderHeight,
    }));
    assert.notEqual(context.resolveGalleryBarContext({ scrollTop: scrollEl.scrollTop, groups: legacy }).artist, '3 Inches of Blood');
  });
}

test('mobile pinch animation coalesces a frame and cannot redraw after cancellation', () => {
  const { context } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  const callbacks = new Map();
  context.scheduleBrowserAnimationFrame = callback => { const id = callbacks.size + 1; callbacks.set(id, callback); return id; };
  context.cancelBrowserAnimationFrame = id => callbacks.delete(id);
  const preview = { density: 3, frame: 0, prepared: true };
  grid._pinchPreview = preview;
  const draws = [];
  grid.drawPinchPreview = item => draws.push(item.density);
  grid.updatePinchPreview(2.9);
  grid.updatePinchPreview(2.7);
  grid.updatePinchPreview(2.6);
  assert.equal(callbacks.size, 1);
  const callback = [...callbacks.values()][0];
  callback();
  assert.deepEqual(draws, [2.6]);
  grid.updatePinchPreview(2.4);
  const lateCallback = [...callbacks.values()].at(-1);
  grid._pinchPreview = null;
  lateCallback();
  assert.deepEqual(draws, [2.6]);
});

for (const mode of ['cards', 'covers']) {
  test(`mobile ${mode} prepares a bounded swept union without reparenting touched nodes and restores every temporary style`, () => {
    const { context } = createRuntimeContext();
    const grid = vm.runInContext('virtualGrid', context);
    const makeNode = (kind, key = '') => {
      const attributes = new Map();
      const node = { kind, cacheKey: key, style: {}, children: [], parentNode: null,
        getAttribute(name) { return attributes.get(name) ?? null; },
        setAttribute(name, value) { attributes.set(name, String(value)); if (name === 'style') this.style = { retained: String(value) }; },
        removeAttribute(name) { attributes.delete(name); if (name === 'style') this.style = {}; },
        appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
        remove() { this.parentNode.children = this.parentNode.children.filter(child => child !== this); this.parentNode = null; },
        get firstElementChild() { return this.children[0] || null; },
        getBoundingClientRect() { return { top: kind === 'rows' ? 42 : 0, width: 119, height: mode === 'covers' ? 119 : 227 }; },
        querySelector(selector) {
          if (selector === '.artist-rows') return this.children.find(child => child.kind === 'rows');
          return null;
        },
        querySelectorAll(selector) {
          const all = this.children.flatMap(child => [child, ...child.querySelectorAll('*')]);
          if (selector === '*') return all;
          if (selector === '.album-card') return all.filter(child => child.kind === 'card');
          if (selector === '.artist-rows, .album-row') return all.filter(child => ['rows', 'row'].includes(child.kind));
          return [];
        },
      };
      Object.defineProperty(node, 'innerHTML', { set(value) {
        this.appendChild(makeNode('card', `artist:pinch-union\u0000${value}`));
      } });
      return node;
    };
    const albums = Array.from({ length: 500 }, (_, index) => ({ key: `pinch-${index}`, name: `Album ${index}` }));
    const section = { kind: 'artist', sectionKey: 'pinch-union', group: { artist: 'Pinch Artist', albums } };
    grid.sections = [section];
    const sectionKey = grid.getRenderedSectionKey(section);
    section.blocksData = grid.getBlocksForSection(section);
    const container = makeNode('container');
    const sectionNode = container.appendChild(makeNode('section'));
    sectionNode.setAttribute('data-virtual-section-key', sectionKey);
    const rows = sectionNode.appendChild(makeNode('rows'));
    const originalRow = rows.appendChild(makeNode('row'));
    const originals = albums.slice(0, 6).map(album => originalRow.appendChild(makeNode('card', `${sectionKey}\u0000${album.key}`)));
    originals[0].setAttribute('style', '--retained-card-color: red;');
    const originalParents = originals.map(card => card.parentNode);
    grid.containerEl = container;
    grid.scrollEl = Object.assign(makeNode('scroll'), { clientWidth: 390, clientHeight: 640, scrollTop: 0, scrollLeft: 0 });
    grid.topSpacerEl = makeNode('spacer');
    grid.bottomSpacerEl = makeNode('spacer');
    grid.totalHeight = 40000;
    grid.getAlbumCardNodeCacheKey = card => card.cacheKey;
    grid.getLayoutConfig = () => ({ renderAlbumHtml: album => album.key });
    grid.activateGalleryCoverImages = () => {};
    grid.clearTouchScrollGestureTarget = () => {};
    grid.scheduleSettledMeasurement = () => {};
    context.document.createElement = () => makeNode('row');
    const preview = {
      mode, columns: 3, anchorKey: originals[0].cacheKey,
      anchor: { scrollTop: 0, offsetTop: 42, artworkInset: 0, artworkTrim: 0, artworkFraction: .5 },
      sectionByKey: new Map([[sectionKey, section]]), blocksByColumns: new Map(),
      styles: new Map(), added: [], cards: new Map(), bodyHeights: new Map(), headerHeights: new Map(),
      frame: 0, density: 3, prepared: false,
    };
    grid._pinchPreview = preview;
    grid.preparePinchPreview(preview);
    assert.equal(preview.prepared, true);
    assert.equal(container.getAttribute('data-mobile-pinch-preview'), 'true');
    assert.ok(preview.cards.size > originals.length, 'The swept viewport must mount needed endpoint cards.');
    assert.ok(preview.cards.size < 100, 'A viewport union cannot mount the complete 500-album library.');
    assert.equal(container.querySelectorAll('.album-card').length, preview.cards.size);
    assert.deepEqual(originals.map(card => card.parentNode), originalParents, 'The touch target and row ancestors stay mounted.');
    assert.equal(originalRow.parentNode, rows);
    assert.equal(rows.parentNode, sectionNode);
    assert.equal(sectionNode.parentNode, container);
    assert.ok(preview.added.length > 0);
    const added = [...preview.added];
    Object.assign(originals[0].style, { left: '10px', top: '20px' });
    grid._touchScrollGestureActive = true;
    grid._albumCardPointerGestureActive = true;
    assert.equal(grid.finishPinchPreview(3, { cancelled: true }), null);
    assert.equal(grid._pinchPreview, null);
    assert.equal(container.getAttribute('data-mobile-pinch-preview'), null);
    assert.equal(container.querySelectorAll('.album-card').length, originals.length);
    assert.ok(added.every(node => node.parentNode === null));
    assert.equal(originals[0].getAttribute('style'), '--retained-card-color: red;');
    assert.deepEqual(originals[0].style, { retained: '--retained-card-color: red;' });
    assert.ok(originals.slice(1).every(card => Object.keys(card.style).length === 0));
    assert.equal(originalRow.getAttribute('style'), null);
    assert.equal(grid._touchScrollGestureActive, false);
    assert.equal(grid._albumCardPointerGestureActive, false);
    assert.equal(grid.finishPinchPreview(3, { cancelled: true }), null, 'Repeated cleanup is harmless.');
  });
}

test('pinch settlement restores the fractional artwork point of the exact repeated occurrence', () => {
  const { context, scrollEl } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  const key = 'same-release';
  const wrong = context.createAlbumTitleButton(key, { top: -900, bottom: -650, height: 250 }, 'artist:earlier-occurrence', 'Same Release', '2026');
  const correct = context.createAlbumTitleButton(key, { top: 400, bottom: 650, height: 250 }, 'artist:anchored-occurrence', 'Same Release', '2026');
  wrong.matches = correct.matches = () => true;
  context.__albumTitleButtons = [wrong, correct];
  scrollEl.scrollTop = 5000;
  grid.restoreScrollAnchor({ scrollTop: 5000, scrollLeft: 0, albumKey: key, albumName: 'Same Release', albumYear: '2026',
    triggerKind: 'artbox', anchorBox: 'trigger', sectionOccurrenceKey: 'artist:anchored-occurrence', artworkFraction: .4, offsetTop: 300 });
  assert.equal(scrollEl.scrollTop, 5200, 'Restore the artwork point 400 + .4*250, not the title, card top or earlier duplicate.');
});

test('queued row measurement retains the pinch midpoint until settled and native scrolling retires it', () => {
  const { context, containerEl, scrollEl } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  const frames = [];
  context.scheduleBrowserAnimationFrame = callback => { frames.push(callback); return frames.length; };
  grid._measureRaf = null;
  const anchor = { scrollTop: 4800, albumKey: 'midpoint-release', artworkFraction: .4, offsetTop: 300 };
  grid._pinchSettlementAnchor = anchor;
  grid.captureScrollAnchor = () => { throw new Error('Queued settlement replaced the midpoint with first-visible-card state.'); };
  const section = { blockHeights: [100], blockMeasureKeys: ['row:midpoint'] };
  grid.sectionByKey = new Map([['midpoint-section', section]]);
  containerEl.querySelectorAll = selector => selector === '.album-row[data-section-key][data-block-index]' ? [{
    getAttribute: name => name === 'data-section-key' ? 'midpoint-section' : '0',
    getBoundingClientRect: () => ({ height: 180 }),
  }] : [];
  grid.recalculate = () => {};
  grid.render = () => {};
  const restored = [];
  grid.stabilizeScrollAfterMeasurement = value => restored.push(value);
  grid.scheduleMeasureRows(true);
  frames.shift()();
  assert.deepEqual(restored, [anchor]);
  assert.equal(section.blockHeights[0], 180);
  assert.equal(grid._pinchSettlementAnchor, anchor);
  grid.measureRenderedRows();
  assert.equal(grid._pinchSettlementAnchor, null, 'A settled no-change measurement retires the midpoint hold.');
  grid._pinchSettlementAnchor = anchor;
  scrollEl.dispatchEvent({ type: 'wheel' });
  assert.equal(grid._pinchSettlementAnchor, null, 'A new native scrolling intent wins over old pinch settlement.');
});

for (const scenario of [
  { name: 'bottom', maxScroll: 160, initialScroll: 160, artworkTop: 340, expectedScroll: 160, expectedPhase: '' },
  { name: 'top', maxScroll: 160, initialScroll: 20, artworkTop: -100, expectedScroll: 0, expectedPhase: '' },
  { name: 'fractional in-range', maxScroll: 1000, initialScroll: 100, artworkTop: 300.25, expectedScroll: 200, expectedPhase: '0 -0.25px' },
  { name: 'fractional near-bottom', maxScroll: 160, initialScroll: 100, artworkTop: 259.625, expectedScroll: 160, expectedPhase: '0 0.375px' },
]) {
  test(`pinch artwork settlement respects the ${scenario.name} scroll clamp without translating content out of bounds`, () => {
    const { context, scrollEl, containerEl } = createRuntimeContext();
    const grid = vm.runInContext('virtualGrid', context);
    let actualScroll = scenario.initialScroll;
    Object.defineProperty(scrollEl, 'scrollTop', {
      get: () => actualScroll,
      set: value => { actualScroll = Math.max(0, Math.min(scenario.maxScroll, Math.round(value))); },
    });
    scrollEl.scrollHeight = scrollEl.clientHeight + scenario.maxScroll;
    const trigger = context.createAlbumTitleButton('clamped-pinch', {
      top: scenario.artworkTop, bottom: scenario.artworkTop + 250, height: 250,
    }, 'artist:pinch-clamp', 'Clamped Pinch', '2026');
    trigger.matches = () => true;
    context.__albumTitleButtons = [trigger];
    grid.restoreScrollAnchor({ scrollTop: scenario.initialScroll, scrollLeft: 0, albumKey: 'clamped-pinch',
      albumName: 'Clamped Pinch', albumYear: '2026', triggerKind: 'artbox', anchorBox: 'trigger',
      sectionOccurrenceKey: 'artist:pinch-clamp', artworkFraction: .4, offsetTop: 300 });
    assert.equal(scrollEl.scrollTop, scenario.expectedScroll);
    assert.equal(containerEl.style.translate || '', scenario.expectedPhase,
      'Unattainable pinch anchors must not compensate scrollMax with a large visual shift; retain genuine subpixel compensation.');
  });
}

for (const mode of ['cards', 'covers']) {
  for (const navigationWins of [false, true]) {
    test(`mobile ${mode} pinch ${navigationWins ? 'discards an older deferred update when navigation wins' : 'applies the newest deferred gallery update after release'}`, () => {
      const { context } = createRuntimeContext();
      const grid = vm.runInContext('virtualGrid', context);
      grid.primeVisibleCoverImages = () => {};
      context.state.gallery.mainState = context.createGalleryMainState({ view: mode });
      const group = artist => ({ artist, albums: [{ key: `${artist}-album`, name: `${artist} Album`, album_artist: artist, tracks: [] }] });
      grid.setGroups([], [], [group('Before')]);
      const originalSections = grid.sections;
      const previewAttributes = new Map([['data-mobile-pinch-preview', 'true']]);
      grid.containerEl.removeAttribute = name => previewAttributes.delete(name);
      const timers = new Map();
      let nextTimer = 1;
      context.scheduleBrowserTimeout = callback => { const id = nextTimer++; timers.set(id, callback); return id; };
      context.clearBrowserTimeout = id => timers.delete(id);
      let cancellations = 0;
      context.cancelMobileGalleryPinch = () => { cancellations++; grid.finishPinchPreview(3, { cancelled: true }); };
      grid._pinchPreview = { mode, styles: new Map(), added: [], anchor: { scrollTop: 0 }, frame: 0 };
      const options = { preserveScroll: true, preserveMountedGalleryChildren: true };
      grid.setGroups([], [], [group('Older refresh')], options);
      grid.setGroups([], [], [group('Latest refresh')], options);
      assert.equal(grid.sections, originalSections, 'Background refresh must not replace the touched gallery.');
      assert.equal(grid._deferredSetGroups.fallbackGroups[0].artist, 'Latest refresh');
      assert.equal(cancellations, 0);
      if (navigationWins) grid.setGroups([], [], [group('New navigation')], { resetScrollForUserArtistSelection: true });
      else grid.finishPinchPreview(3);
      assert.equal(grid._pinchPreview, null);
      assert.equal(previewAttributes.has('data-mobile-pinch-preview'), false);
      // Deliver the queued settlement callback after release or newer navigation.
      for (const [id, callback] of [...timers]) { timers.delete(id); callback(); }
      assert.equal(grid._deferredSetGroups, null);
      assert.equal(grid.sections[0].group.artist, navigationWins ? 'New navigation' : 'Latest refresh');
      assert.equal(cancellations, navigationWins ? 1 : 0);
      assert.ok(grid.sections[0].blockHeights.length > 0, 'The winning gallery must have usable row geometry.');
    });
  }
}

test('BI virtual grid scroll and wheel frames find the visible window by binary search at production scale', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  // One wheel intent plus one scroll event and the frame it renders, in the
  // middle of an all-artists gallery.
  const scrollFrame = async (artistCount) => {
    const { context, scrollEl } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    const render = virtualGrid.render;
    virtualGrid.render = () => {};
    const groups = Array.from({ length: artistCount }, (_, index) => ({
      artist: `Artist ${index}`,
      albums: [{ key: `album-${index}`, name: `Album ${index}`, year: '2000' }],
    }));
    virtualGrid.setGroups([], [], groups, { preserveScroll: false });
    virtualGrid.render = render;
    const counter = createInteractionCounter();
    virtualGrid.sections = countedCollection(virtualGrid.sections, counter);
    scrollEl.scrollTop = virtualGrid.sections[Math.floor(artistCount / 2)].top;
    virtualGrid.render();
    return counter.measure(() => {
      scrollEl.scrollTop += 300;
      virtualGrid.onUserScrollIntent({ type: 'wheel' });
      virtualGrid.onScroll();
      virtualGrid.render();
    });
  };
  const { large } = await measureScalePair({
    id: 'js:runtime/virtual-artist-grid.js#VirtualArtistGrid.constructor',
    small: 20,
    large: 14000,
    run: scrollFrame,
    budgets: { itemsVisited: 40, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 24 },
  });
  assert.ok(large.itemsVisited > 0);
});

const bootstrapGalleryHandlersPath = path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'bootstrap-gallery-event-handlers.js',
);

// An all-artists gallery with `artistCount` loaded artist sections whose reads
// are counted, plus the gallery jump owners, driven one animation frame at a time.
function loadCountedGallery(artistCount) {
  const { countedCollection, createInteractionCounter } = require('../helpers/bounded-interaction-counter');
  const runtime = createRuntimeContext();
  const { context } = runtime;
  vm.runInContext(fs.readFileSync(bootstrapGalleryHandlersPath, 'utf8'), context, { filename: bootstrapGalleryHandlersPath });
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const counter = createInteractionCounter();
  const frames = new Map();
  let nextFrame = 0;
  context.scheduleBrowserAnimationFrame = (callback) => {
    counter.count('animationFrames');
    nextFrame += 1;
    frames.set(nextFrame, callback);
    return nextFrame;
  };
  context.cancelBrowserAnimationFrame = frameId => frames.delete(frameId);
  context.scheduleBrowserTimeout = () => {
    counter.count('timers');
    return 0;
  };
  context.state.ui = {};
  const groups = Array.from({ length: artistCount }, (_, index) => ({
    artist: `Artist ${index}`,
    albums: [{ key: `album-${index}`, name: `Album ${index}`, year: '2000' }],
  }));
  context.state.view = { ...context.state.view, query: '', selected_artist: '', artist_groups: groups };
  const runFrame = (frameId) => {
    const callback = frames.get(frameId);
    assert.equal(typeof callback, 'function', `frame ${frameId} is pending`);
    frames.delete(frameId);
    callback();
  };
  const runNextFrame = () => runFrame(Math.min(...frames.keys()));
  // Regrouping replaces the sections, so count the replacement's reads too.
  const countSections = () => { virtualGrid.sections = countedCollection(virtualGrid.sections, counter); };
  virtualGrid.setGroups([], [], groups, { preserveScroll: false });
  while (frames.size) runNextFrame();
  countSections();
  return { ...runtime, counter, countSections, frames, runFrame, runNextFrame, virtualGrid };
}

const artistSection = (virtualGrid, artist) => virtualGrid.sections.find(section => section.group?.artist === artist);

test('BI root gallery artist alignment frame finds the artist by index at production scale', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const alignmentFrame = async (artistCount) => {
    const { context, counter, runNextFrame, scrollEl, virtualGrid } = loadCountedGallery(artistCount);
    const target = `Artist ${artistCount - 1}`;
    context.stabilizeRootGalleryArtistAlignment(target);
    const counts = await counter.measure(runNextFrame);
    const section = artistSection(virtualGrid, target);
    assert.equal(scrollEl.scrollTop, section.top + virtualGrid.sectionHeaderHeight, 'the frame jumps to the requested artist');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/bootstrap-gallery-event-handlers.js#align',
    small: 20,
    large: 14000,
    run: alignmentFrame,
    budgets: { itemsVisited: 40, animationFrames: 3, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 24 },
  });
  assert.ok(large.itemsVisited > 0 && small.itemsVisited > 0);
});

test('BI anchored root gallery jump retries an unrendered artist without scanning loaded sections', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const retryFrame = async (artistCount) => {
    const { context, counter, frames, runNextFrame } = loadCountedGallery(artistCount);
    let requests = 0;
    context.renderLibraryLoader = () => {};
    context.buildApiUrl = () => '/view-data?gallery_anchor_artist=Anchored';
    context.fetchAndRender = () => {
      requests += 1;
      context.state.view = { ...context.state.view, gallery_page: { anchor_artist: 'Anchored' } };
      return Promise.resolve(true);
    };
    assert.equal(await context.scrollRootGalleryToArtist('Anchored'), true);
    assert.equal(requests, 1);
    assert.equal(frames.size, 1, 'the anchored artist is not mounted yet, so the jump retries next frame');
    const counts = await counter.measure(runNextFrame);
    assert.equal(frames.size, 1, 'the retry keeps waiting for the anchored page');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/bootstrap-gallery-event-handlers.js#scrollWhenRendered',
    small: 20,
    large: 14000,
    run: retryFrame,
    budgets: { itemsVisited: 0, animationFrames: 1, renderCommits: 0, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

// One rendered row whose measured height differs from the modeled estimate.
function measuredGalleryRow(virtualGrid, artist, height) {
  const section = artistSection(virtualGrid, artist);
  return {
    getAttribute: name => (name === 'data-section-key' ? section.sectionKey : name === 'data-block-index' ? '0' : ''),
    getBoundingClientRect: () => ({ top: 0, bottom: height, height }),
  };
}

test('BI row measurement frame relayouts only the measured section at production scale', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const measurementFrame = async (artistCount) => {
    const { containerEl, counter, runFrame, virtualGrid } = loadCountedGallery(artistCount);
    let rows = [];
    containerEl.querySelectorAll = selector => (selector === '.album-row[data-section-key][data-block-index]' ? rows : []);
    // The first measured row replaces the estimate everywhere; later rows reflow alone.
    rows = [measuredGalleryRow(virtualGrid, 'Artist 0', 300)];
    virtualGrid.scheduleMeasureRows(true);
    runFrame(virtualGrid._measureRaf);
    const middle = Math.floor(artistCount / 2);
    const measured = artistSection(virtualGrid, `Artist ${middle}`);
    const following = artistSection(virtualGrid, `Artist ${middle + 1}`);
    const followingTop = following.top;
    const totalHeight = virtualGrid.totalHeight;
    rows = [measuredGalleryRow(virtualGrid, `Artist ${middle}`, 360)];
    virtualGrid.scheduleMeasureRows(true);
    const counts = await counter.measure(() => runFrame(virtualGrid._measureRaf));
    assert.equal(measured.blockHeights[0], 360);
    assert.equal(following.top, followingTop + 60, 'later sections move by the measured height change');
    assert.equal(virtualGrid.totalHeight, totalHeight + 60);
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/virtual-artist-grid.js#VirtualArtistGrid.scheduleMeasureRows',
    small: 20,
    large: 14000,
    run: measurementFrame,
    budgets: { itemsVisited: 40, animationFrames: 3, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 24 },
  });
  assert.ok(large.itemsVisited > 0 && small.itemsVisited > 0);
});

test('row measurement keeps section geometry identical to a full relayout', () => {
  const { containerEl, runFrame, virtualGrid } = loadCountedGallery(40);
  let rows = [measuredGalleryRow(virtualGrid, 'Artist 0', 300)];
  containerEl.querySelectorAll = selector => (selector === '.album-row[data-section-key][data-block-index]' ? rows : []);
  virtualGrid.scheduleMeasureRows(true);
  runFrame(virtualGrid._measureRaf);
  rows = [measuredGalleryRow(virtualGrid, 'Artist 7', 410), measuredGalleryRow(virtualGrid, 'Artist 30', 180)];
  virtualGrid.scheduleMeasureRows(true);
  runFrame(virtualGrid._measureRaf);
  const geometry = () => virtualGrid.sections.map(section => [section.top, section.bottom, section.height]);
  const incremental = { sections: geometry(), totalHeight: virtualGrid.totalHeight };
  virtualGrid.recalculate({ preserveColumnGeometry: true });
  assert.deepEqual({ sections: geometry(), totalHeight: virtualGrid.totalHeight }, incremental);
});

test('BI settled scroll restore frame resolves the anchored section by index at production scale', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const restoreFrame = async (artistCount) => {
    const { counter, countSections, runFrame, scrollEl, virtualGrid } = loadCountedGallery(artistCount);
    const artist = `Artist ${artistCount - 2}`;
    const section = artistSection(virtualGrid, artist);
    const anchor = {
      scrollLeft: 0,
      scrollTop: section.top + 50,
      albumKey: `album-${artistCount - 2}`,
      albumName: `Album ${artistCount - 2}`,
      albumYear: '2000',
      sectionOccurrenceKey: virtualGrid.getRenderedSectionKey(section),
      offsetTop: 10,
    };
    const groups = virtualGrid.sections.filter(candidate => candidate.kind === 'artist').map(candidate => candidate.group);
    virtualGrid.setGroups([], [], groups, { preserveScroll: true, semanticScrollAnchor: anchor });
    countSections();
    scrollEl.scrollTop = 0;
    const counts = await counter.measure(() => runFrame(virtualGrid._scrollRestoreRaf));
    const restored = artistSection(virtualGrid, artist);
    assert.equal(scrollEl.scrollTop, restored.top + virtualGrid.sectionHeaderHeight + restored.blockOffsets[0] - 10);
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/virtual-artist-grid.js#scheduleSettledScrollRestore',
    small: 20,
    large: 14000,
    run: restoreFrame,
    budgets: { itemsVisited: 40, animationFrames: 3, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 24 },
  });
  assert.ok(large.itemsVisited > 0 && small.itemsVisited > 0);
});

test('BI deferred cover resume frame waits for grid settlement without touching loaded sections', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const deferredResumeFrame = async (artistCount) => {
    const { context, counter, frames, runNextFrame, virtualGrid } = loadCountedGallery(artistCount);
    const token = virtualGrid.suspendSelectedArtistCoverLoadsForUserAction();
    virtualGrid._measureRaf = 1;
    assert.equal(virtualGrid.resumeSelectedArtistCoverLoadsAfterUserAction(token), true);
    const resumes = context.galleryCoverSchedulerResumes;
    const counts = await counter.measure(runNextFrame);
    assert.equal(frames.size, 1, 'pending measurement keeps the resume deferred');
    assert.equal(context.galleryCoverSchedulerResumes, resumes);
    virtualGrid._measureRaf = null;
    runNextFrame();
    assert.equal(context.galleryCoverSchedulerResumes, resumes + 1, 'settlement resumes cover loads once');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/virtual-artist-grid.js#VirtualArtistGrid.resumeSelectedArtistCoverLoadsAfterUserAction',
    small: 20,
    large: 14000,
    run: deferredResumeFrame,
    budgets: { itemsVisited: 0, animationFrames: 1, renderCommits: 0, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

const mobileNavigationPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'mobile-navigation.js');

test('BI mobile gallery return frame restores the saved anchor by index at production scale', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const returnFrame = async (artistCount) => {
    const gallery = loadCountedGallery(artistCount);
    const { context, counter, frames, scrollEl, virtualGrid } = gallery;
    vm.runInContext(fs.readFileSync(mobileNavigationPath, 'utf8'), context, { filename: mobileNavigationPath });
    context.window.history = { state: {} };
    context.handleGalleryBootstrapPopState = () => {};
    let chromeUpdates = 0;
    context.updateGalleryMainChrome = () => { chromeUpdates += 1; };
    context.requestAnimationFrame = callback => context.scheduleBrowserAnimationFrame(callback);
    const index = artistCount - 2;
    const section = artistSection(virtualGrid, `Artist ${index}`);
    // The saved parent anchor names an album whose card is not mounted.
    const parentScrollAnchor = {
      scrollLeft: 0,
      scrollTop: section.top + 50,
      albumKey: `album-${index}`,
      albumName: `Album ${index}`,
      albumYear: '2000',
      sectionOccurrenceKey: virtualGrid.getRenderedSectionKey(section),
      offsetTop: 10,
    };
    context.restoreMobileGalleryParent({ parentScrollAnchor });
    assert.equal(frames.size >= 1, true, 'the return schedules its settling frame');
    scrollEl.scrollTop = 0;
    const counts = await counter.measure(() => gallery.runFrame(Math.max(...frames.keys())));
    assert.equal(scrollEl.scrollTop, section.top + virtualGrid.sectionHeaderHeight + section.blockOffsets[0] - 10);
    assert.equal(chromeUpdates, 1, 'the settled return updates the gallery chrome once');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/mobile-navigation.js#restoreMobileGalleryParent',
    small: 20,
    large: 14000,
    run: returnFrame,
    budgets: { itemsVisited: 0, animationFrames: 0, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

// Root gallery continuation: the real page request, merge, view application,
// gallery model and grid append, with the loaded groups and grid sections counted.
const responseStateHelpersPath = path.join(path.dirname(helperPath), 'response-state-helpers.js');
const galleryRefreshPath = path.join(path.dirname(helperPath), 'gallery-refresh-and-status.js');
const ROOT_PAGE_SIZE = 50;

// A next page that continues the last loaded artist, then adds the following artists.
function rootContinuationPage(first) {
  const artist = index => ({ artist: `Artist ${index}`, albums: [{ key: `album-${index}`, name: `Album ${index}`, year: '2000' }] });
  return {
    artist_groups: [
      { artist: `Artist ${first - 1}`, albums: [{ key: `album-${first - 1}-b`, name: `Album ${first - 1} b`, year: '2001' }] },
      ...Array.from({ length: ROOT_PAGE_SIZE - 1 }, (_, offset) => artist(first + offset)),
    ],
    gallery_page: { revision: 'r1', has_more: true, next_cursor: `after-${first + ROOT_PAGE_SIZE - 2}` },
  };
}

function loadCountedRootContinuation(loadedCount) {
  const { countedCollection } = require('../helpers/bounded-interaction-counter');
  const gallery = loadCountedGallery(loadedCount);
  const { context, counter, frames, scrollEl, virtualGrid } = gallery;
  for (const sourcePath of [responseStateHelpersPath, galleryRefreshPath]) {
    vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  }
  const pages = new Map();
  Object.assign(context, { AbortController, URL, structuredClone, appBootstrap: { getInitialView: () => ({}) } });
  context.window.location = { href: 'http://localhost/' };
  context.fetchRetryingPendingProjection = (url) => {
    counter.count('requests');
    const payload = pages.get(new URL(url, 'http://localhost').searchParams.get('gallery_cursor'));
    return Promise.resolve({ ok: true, status: 200, json: async () => structuredClone(payload) });
  };
  context.buildApiUrl = () => '/view-data?surface=albums';
  context.showToast = (message) => { throw new Error(message); };
  context.state.busy = false;
  context.state.ui = { viewStateRevision: 1 };
  context.state.view = {
    ...context.state.view,
    surface_request: 'albums',
    artist_groups: context.state.view.artist_groups,
    gallery_page: { revision: 'r1', has_more: true, next_cursor: `after-${loadedCount - 1}` },
  };
  // The gallery bar shows the loaded totals; it starts current, as after the first render.
  const fakeNode = () => ({
    hidden: false, textContent: '', innerHTML: '', dataset: {},
    remove() {}, setAttribute() {}, removeAttribute() {}, insertAdjacentHTML() {},
  });
  const summary = fakeNode();
  const parts = { '[data-gallery-context-name]': fakeNode(), '[data-gallery-context-summary]': summary };
  const bar = { ...fakeNode(), querySelector: selector => parts[selector] || null };
  context.document.querySelector = selector => (selector === '[data-gallery-bar-instance="gallery"]' ? bar : null);
  context.updateGalleryMainChrome();
  const chrome = () => {
    const { context: inputs } = vm.runInContext('galleryMainChromeInputs', context);
    return { artistCount: inputs.artistCount, albumCount: inputs.albumCount, name: parts['[data-gallery-context-name]'].textContent, summary: summary.textContent };
  };
  // Serves the next page for the cursor the loaded gallery ends at, with the viewport near the end.
  const prepareNextPage = () => {
    const { artist_groups: groups, gallery_page: page } = context.state.view;
    pages.set(page.next_cursor, rootContinuationPage(groups.length));
    scrollEl.scrollHeight = virtualGrid.totalHeight;
    scrollEl.scrollTop = Math.max(0, virtualGrid.totalHeight - scrollEl.clientHeight * 2);
  };
  // Counts every read of the loaded groups and grid sections from here on. A
  // list that is already counted keeps its identity; a replaced one is counted anew.
  const countedLists = new WeakSet();
  const counted = (list) => {
    if (countedLists.has(list)) return list;
    const proxy = countedCollection(list, counter);
    countedLists.add(proxy);
    return proxy;
  };
  const countLoaded = () => {
    context.state.view.artist_groups = counted(context.state.view.artist_groups);
    virtualGrid._sections = counted(virtualGrid._sections);
  };
  virtualGrid._sections = Array.from(virtualGrid._sections);
  countLoaded();
  return { ...gallery, chrome, countLoaded, prepareNextPage };
}

const settleRootContinuation = async () => { for (let turn = 0; turn < 10; turn += 1) await new Promise(setImmediate); };

// Each entry's frame loads and appends the next page: the frame a continuation
// schedules for the following page, and the double frame renderView schedules.
const ROOT_CONTINUATION_FRAMES = {
  'js:runtime/gallery-refresh-and-status.js#loadNextRootGalleryPage#2': async ({ context, frames, runFrame }) => {
    assert.equal(await context.loadNextRootGalleryPage(), true, 'the first page warms the loaded-artist index');
    return () => runFrame(Math.max(...frames.keys()));
  },
  'js:runtime/gallery-refresh-and-status.js#renderView': async ({ context, frames, runFrame }) => {
    assert.equal(await context.loadNextRootGalleryPage(), true, 'the first page warms the loaded-artist index');
    frames.clear();
    Object.assign(context, { HTMLFormElement: class {}, renderRelated() {}, renderLibraryLoader() {}, renderSidebar() {} });
    context.renderView({ preserveMountedGallery: true });
    const outer = Math.max(...frames.keys());
    return () => {
      runFrame(outer);
      runFrame(Math.max(...frames.keys()));
    };
  },
};

for (const [id, warmUp] of Object.entries(ROOT_CONTINUATION_FRAMES)) test(`BI a root gallery continuation appends one page with constant work at production scale (${id.split('#').slice(1).join('#')})`, async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const appendPage = async (loadedCount) => {
    const gallery = loadCountedRootContinuation(loadedCount);
    const { chrome, context, countLoaded, counter, prepareNextPage, virtualGrid } = gallery;
    prepareNextPage();
    const runFrames = await warmUp(gallery);
    const loadedBefore = context.state.view.artist_groups.length;
    prepareNextPage();
    countLoaded();
    const { scrollEl } = gallery;
    const visible = [scrollEl.scrollTop, ...Array.from(virtualGrid.sections.slice(0, -1), section => section.top)];
    const counts = await counter.measure(async () => {
      runFrames();
      await settleRootContinuation();
    });
    assert.deepEqual([scrollEl.scrollTop, ...Array.from(virtualGrid.sections.slice(0, loadedBefore - 1), section => section.top)], visible,
      'the viewport and every earlier section keep their place');
    const groups = Array.from(context.state.view.artist_groups);
    const names = groups.map(group => group.artist);
    assert.equal(groups.length, loadedBefore + ROOT_PAGE_SIZE - 1, 'the split artist merges and the rest append');
    assert.equal(new Set(names).size, names.length, 'no artist appears twice');
    assert.deepEqual(
      Array.from(groups[loadedBefore - 1].albums, album => album.key),
      [`album-${loadedBefore - 1}`, `album-${loadedBefore - 1}-b`],
      'the split artist keeps its albums from both pages in order',
    );
    assert.deepEqual(Array.from(virtualGrid.sections, section => section.group.artist), names, 'sections follow the loaded groups');
    const appendedChrome = chrome();
    assert.deepEqual([appendedChrome.artistCount, appendedChrome.albumCount], [groups.length, groups.length + 2]);
    context.updateGalleryMainChrome();
    assert.deepEqual(chrome(), appendedChrome, 'the appended bar equals a full chrome update');
    const appended = Array.from(virtualGrid.sections, section => [section.sectionKey, section.top, section.height]);
    virtualGrid.recalculate({ preserveColumnGeometry: true });
    assert.deepEqual(Array.from(virtualGrid.sections, section => [section.sectionKey, section.top, section.height]), appended,
      'the appended layout equals a full relayout');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id,
    small: 20,
    large: 14000,
    run: appendPage,
    budgets: { itemsVisited: 120, requests: 1, animationFrames: 3 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 24 },
  });
  assert.ok(small.itemsVisited > 0 && large.itemsVisited > 0, 'the counted groups and sections were read');
});

test('a superseded root gallery continuation neither appends nor repaints', async () => {
  const gallery = loadCountedRootContinuation(40);
  const { context, prepareNextPage, virtualGrid } = gallery;
  prepareNextPage();
  const mountedView = context.state.view;
  const mountedSections = virtualGrid.sections;
  const lastKey = virtualGrid.lastKey;
  const load = context.loadNextRootGalleryPage();
  context.state.ui.viewStateRevision += 1;
  assert.equal(await load, false);
  assert.equal(context.state.view, mountedView);
  assert.equal(context.state.view.artist_groups.length, 40);
  assert.equal(virtualGrid.sections, mountedSections);
  assert.equal(virtualGrid.sections.length, 40);
  assert.equal(virtualGrid.lastKey, lastKey, 'nothing was rendered');
});

test('a root window refresh holds the scroll offset over the artists it drops until earlier pages return', () => {
  const { context, scrollEl, virtualGrid, frames, runNextFrame } = loadCountedGallery(400);
  const groups = Array.from(context.state.view.artist_groups);
  const sectionOf = artist => virtualGrid.sections.find(section => section.group.artist === artist);
  const visibleTop = () => sectionOf('Artist 300').top - scrollEl.scrollTop;
  scrollEl.scrollTop = sectionOf('Artist 300').top + 50;
  const heldScrollTop = scrollEl.scrollTop;
  // The visible album keeps its viewport offset through every render.
  virtualGrid.captureScrollAnchor = () => ({ scrollTop: scrollEl.scrollTop, albumKey: 'album-300' });
  virtualGrid.restoreScrollAnchor = () => { scrollEl.scrollTop = sectionOf('Artist 300').top + 50; };
  context.isPagedRootGallery = () => true;
  const mount = (first, hasPrevious, options = {}) => {
    const shown = groups.slice(first, 340);
    context.state.view = { ...context.state.view, artist_groups: shown, gallery_page: { has_previous: hasPrevious } };
    virtualGrid.setGroups([], [], shown, { preserveScroll: true, ...options });
    while (frames.size) runNextFrame();
  };

  mount(290, true, { holdGalleryScrollTop: true });
  assert.equal(scrollEl.scrollTop, heldScrollTop, 'the window refresh keeps the scroll offset');
  assert.equal(visibleTop(), -50, 'the visible album keeps its place');
  assert.equal(virtualGrid.sections[0].top, virtualGrid.leadingExtent, 'the dropped artists remain as space above the window');
  assert.equal(virtualGrid.totalHeight, virtualGrid.sections.at(-1).bottom);

  const extent = virtualGrid.leadingExtent;
  mount(240, true);
  assert.equal(scrollEl.scrollTop, heldScrollTop, 'an earlier page fills the space instead of moving the gallery');
  assert.ok(virtualGrid.leadingExtent < extent && virtualGrid.leadingExtent > 0);
  assert.equal(virtualGrid.sections[0].top, virtualGrid.leadingExtent);

  mount(260, true);
  assert.ok(virtualGrid.leadingExtent < extent, 'only a window refresh widens the space');
  assert.equal(visibleTop(), -50);

  mount(0, false);
  assert.equal(virtualGrid.leadingExtent, 0, 'the first page removes the space');
  assert.equal(virtualGrid.sections[0].top, 0);
  assert.equal(visibleTop(), -50);
});

test('a root window refresh keeps an absolute scroll position over the same artists', () => {
  const { context, scrollEl, virtualGrid, frames, runNextFrame } = loadCountedGallery(400);
  const groups = Array.from(context.state.view.artist_groups);
  const sectionOf = artist => virtualGrid.sections.find(section => section.group.artist === artist);
  const before = sectionOf('Artist 300').top;
  scrollEl.scrollTop = before + 50;
  const heldScrollTop = scrollEl.scrollTop;
  context.isPagedRootGallery = () => true;
  const shown = groups.slice(290, 340);
  context.state.view = { ...context.state.view, artist_groups: shown, gallery_page: { has_previous: true } };
  // A tag save restores its captured scroll coordinates rather than a visible card.
  virtualGrid.setGroups([], [], shown, {
    preserveScroll: true,
    preserveAbsoluteScroll: true,
    absoluteScrollPosition: { scrollLeft: 0, scrollTop: heldScrollTop },
    holdGalleryScrollTop: true,
  });
  while (frames.size) runNextFrame();
  assert.equal(scrollEl.scrollTop, heldScrollTop);
  assert.equal(sectionOf('Artist 300').top, before, 'the restored coordinates still show the same artist');
});

test('a root window refresh ending above the previous content keeps that end reachable until later pages load', () => {
  const { context, virtualGrid, frames, runNextFrame, bottomSpacerEl } = loadCountedGallery(400);
  const groups = Array.from(context.state.view.artist_groups);
  const previousEnd = virtualGrid.totalHeight;
  context.isPagedRootGallery = () => true;
  const mount = (last, hasMore, options = {}) => {
    const shown = groups.slice(290, last);
    context.state.view = { ...context.state.view, artist_groups: shown, gallery_page: { has_previous: true, has_more: hasMore } };
    virtualGrid.setGroups([], [], shown, { preserveScroll: true, preserveAbsoluteScroll: true, ...options });
    while (frames.size) runNextFrame();
  };
  const bottomSpace = () => Number.parseFloat(bottomSpacerEl.style.height || '0');

  mount(300, true, { holdGalleryScrollTop: true });
  assert.ok(virtualGrid.totalHeight < previousEnd, 'the window ends above the previous content');
  assert.ok(bottomSpace() >= previousEnd - virtualGrid.totalHeight, 'the previous end stays reachable');
  assert.equal(virtualGrid.heldTrailingSpace, previousEnd - virtualGrid.totalHeight);

  mount(300, false);
  assert.equal(virtualGrid.heldTrailingSpace, 0, 'the last page releases the held end');
});

test('a root gallery continuation drops the measured shift of the artist it replaces', async () => {
  const gallery = loadCountedRootContinuation(40);
  const { context, prepareNextPage, virtualGrid } = gallery;
  const last = virtualGrid.sections[virtualGrid.sections.length - 1];
  last.blockHeights = last.blockHeights.map(height => height + 77);
  last.measuredBlockKeys = last.blockMeasureKeys.slice();
  virtualGrid.reflowMeasuredSection(last);
  prepareNextPage();
  assert.equal(await context.loadNextRootGalleryPage(), true);
  const sections = Array.from(virtualGrid.sections);
  sections.slice(1).forEach((section, index) => {
    assert.equal(section.top, sections[index].bottom, `${section.sectionKey} starts where the previous section ends`);
  });
  assert.equal(virtualGrid.totalHeight, sections.at(-1).bottom, 'the total height ends at the last section');
});

test('a root gallery continuation during a held touch defers its append until the touch settles', async () => {
  const gallery = loadCountedRootContinuation(40);
  const { context, prepareNextPage, virtualGrid } = gallery;
  const timers = [];
  context.scheduleBrowserTimeout = (callback) => { timers.push(callback); return timers.length; };
  context.clearBrowserTimeout = (timerId) => { timers[timerId - 1] = null; };
  prepareNextPage();
  virtualGrid._touchScrollGestureActive = true;
  const sequenceBefore = virtualGrid._diagnosticSequence;
  const generationBefore = virtualGrid._renderGeneration;
  assert.equal(await context.loadNextRootGalleryPage(), true);
  assert.equal(context.state.view.artist_groups.length, 40 + ROOT_PAGE_SIZE - 1, 'the loaded state takes the page');
  assert.equal(virtualGrid.sections.length, 40, 'the mounted sections wait for the touch');
  const deferred = virtualGrid.diagnostics.events.filter(event => (
    event.type === 'group-update-deferred' && event.sequence > sequenceBefore
  ));
  assert.equal(deferred.length, 1);
  assert.equal(deferred[0].touchGestureActive, true);
  assert.equal(virtualGrid.hasDeferredMountedGroupUpdate(), true);

  virtualGrid.onTouchScrollEnd({ touches: [] });
  timers.splice(0).forEach(callback => callback?.());
  assert.equal(virtualGrid.hasDeferredMountedGroupUpdate(), false);
  assert.ok(virtualGrid._renderGeneration > generationBefore, 'the replay renders as a new generation');
  assert.deepEqual(
    Array.from(virtualGrid.sections, section => section.group.artist),
    Array.from(context.state.view.artist_groups, group => group.artist),
    'the replayed append follows the loaded groups',
  );
});

test('a page appended after a scroll settles leaves that scroll reported as rendered', async () => {
  const { context, prepareNextPage, runFrame, scrollEl, virtualGrid } = loadCountedRootContinuation(40);
  const timers = new Map();
  let timerId = 0;
  context.scheduleBrowserTimeout = (callback) => { timers.set(++timerId, callback); return timerId; };
  context.clearBrowserTimeout = (id) => { timers.delete(id); };
  const pomSource = fs.readFileSync(path.join(__dirname, '..', '..', 'e2e', 'poms', 'galleryPage.js'), 'utf8');
  const predicateSource = pomSource.slice(
    pomSource.indexOf('export function hasSettledVirtualGalleryRender'),
    pomSource.indexOf('export function hasSettledVirtualGalleryMeasurement'),
  ).replace('export ', '');
  class ScrollSurface {}
  const gallery = Object.assign(new ScrollSurface(), { clientHeight: scrollEl.clientHeight });
  const waitIsSatisfied = new Function(
    'document', 'HTMLElement', 'globalThis',
    `${predicateSource}; return hasSettledVirtualGalleryRender;`,
  )(
    { querySelector: () => gallery },
    ScrollSurface,
    { __ALBUM_HAVEN_VIRTUAL_GRID__: virtualGrid.diagnostics },
  );
  prepareNextPage();
  const priorPosition = scrollEl.scrollTop;
  scrollEl.scrollTop += 240;
  virtualGrid.onScroll();
  runFrame(virtualGrid._raf);
  await settleRootContinuation();
  assert.equal(virtualGrid.hasDeferredMountedGroupUpdate(), true, 'the page waits for the scroll to settle');
  const settled = () => {
    Object.assign(gallery, { scrollTop: scrollEl.scrollTop, scrollHeight: virtualGrid.totalHeight });
    return waitIsSatisfied({ priorPosition, expectedDirection: 1 });
  };
  assert.equal(settled(), true, 'the scroll itself rendered');

  for (const [id, callback] of [...timers]) {
    if (timers.delete(id)) callback();
  }
  assert.equal(virtualGrid.hasDeferredMountedGroupUpdate(), false);
  assert.equal(settled(), true, 'the replayed page must not strand the scroll-render signal');
});

test('a card gesture resolves its album from the current view when the album index lost the key (FTC-TAGS-047)', () => {
  // After a save completed, invalidating the hydrated copy deleted the card's key from the album index
  // while the mounted gallery was kept, so the context menu found no album and disabled Edit Tags.
  const { context } = createRuntimeContext();
  const album = {
    key: 'ддт::ремиксы2', name: 'Ремиксы2', album_artist: 'ДДТ', year: 2000,
    preview_only: true, track_count_preview: 3,
    allowed_actions: { 'library.files.edit_tags': true },
  };
  context.state.view.primary_artist_groups = [{ artist: 'ДДТ', albums: [album] }];
  context.state.view.family_artist_groups = [];
  context.state.view.artist_groups = [];
  context.state.gallery.albumIndex = new Map();
  assert.equal(context.getIndexedAlbum('ддт::ремиксы2'), null);
  assert.equal(context.resolveGalleryCardAlbum('ддт::ремиксы2'), album);
  assert.equal(context.resolveGalleryCardAlbum('ддт::unknown'), null);
  const indexed = { ...album, tracks: [{ path: 'D:/M/1.mp3' }] };
  context.state.gallery.albumIndex.set('ддт::ремиксы2', indexed);
  assert.equal(context.resolveGalleryCardAlbum('ддт::ремиксы2'), indexed, 'a live index entry still wins');
});

// A source change replaces the artist tree a tree click kept, so artists leave or return with it.
{
  const { context } = createRuntimeContext();
  const requests = [];
  context.buildApiUrl = view => `/view-data?category=${(view.visible_library_categories || []).join(',')}`;
  context.fetchAndRender = (url, _push, options) => { requests.push({ url, options }); return Promise.resolve(); };
  context.state.gallery.mainState = context.createGalleryMainState({ sources: { main_library: false } });
  context.state.gallery.sidebarArtistsOverride = [{ artist: 'Kept tree artist', count: 1 }];
  context.state.gallery.sidebarShowAllArtistsOverride = true;
  // The candidate's Sources switch waits for current source totals first; these are current.
  context.state.gallery.sourceTotalsRevision = 0;
  context.state.gallery.sourceTotalsByScope = new Proxy({}, { get: () => ({ albums: 1 }) });
  context.transitionGalleryMain({ type: 'toggle-source', source: 'main_library' });
  assert.equal(context.state.gallery.sidebarArtistsOverride, null);
  assert.equal(context.state.gallery.sidebarShowAllArtistsOverride, null);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].options.preserveSidebarState, false);
}

// The settle timer (and its stalled-timer recheck frame) runs once per stopped scroll: it settles the
// gallery, prefetches the visible cards and measures the mounted rows, whatever the loaded library size.
test('BI a stopped gallery scroll settles once with constant work at production scale', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const settledScroll = async (artistCount) => {
    const { context, counter, frames, runNextFrame, scrollEl, virtualGrid } = loadCountedGallery(artistCount);
    const clock = { now: 1000 };
    context.performance = { now: () => clock.now };
    const timeouts = new Map();
    let nextTimeout = 0;
    context.scheduleBrowserTimeout = (callback) => {
      counter.count('timers');
      nextTimeout += 1;
      timeouts.set(nextTimeout, callback);
      return nextTimeout;
    };
    context.clearBrowserTimeout = timeoutId => timeouts.delete(timeoutId);
    scrollEl.scrollTop = artistSection(virtualGrid, `Artist ${Math.floor(artistCount / 2)}`).top;
    // The scroll itself (wheel intent, scroll render) is not this timer's work; only the settlement is measured.
    const scrollThenSettle = async (delay) => {
      virtualGrid.onUserScrollIntent({ type: 'wheel' });
      virtualGrid.onScroll();
      while (frames.size) runNextFrame();
      const settleTimer = virtualGrid._measureTimeout;
      assert.ok(timeouts.has(settleTimer), 'the scroll schedules the settle timer');
      for (const [id, callback] of [...timeouts]) if (id !== settleTimer) { timeouts.delete(id); callback(); }
      clock.now += delay;
      const counts = await counter.measure(() => {
        const callback = timeouts.get(settleTimer);
        timeouts.delete(settleTimer);
        callback();
        while (frames.size) runNextFrame();
      });
      timeouts.clear();
      assert.equal(virtualGrid.isScrollSettled, true, 'the gallery settles once the scroll stops');
      return counts;
    };
    await scrollThenSettle(96 + 10);
    // A settle timer fired on time, then one delayed by a blocked main thread (settled on its recheck frame).
    const onTime = await scrollThenSettle(96 + 10);
    const stalled = await scrollThenSettle(96 + 400);
    return Object.fromEntries(Object.keys(onTime).map(field => [field, onTime[field] + stalled[field]]));
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/virtual-artist-grid.js#VirtualArtistGrid.scheduleSettledMeasurement',
    small: 20,
    large: 14000,
    run: settledScroll,
    budgets: { itemsVisited: 0, renderCommits: 0, requests: 0, timers: 2, animationFrames: 7 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

// A detached element tree with the geometry the pinch preview reads (phone-width cards).
function pinchNode(kind, key = '') {
  const attributes = new Map();
  const node = { kind, cacheKey: key, style: {}, children: [], parentNode: null,
    getAttribute(name) { return attributes.get(name) ?? null; },
    setAttribute(name, value) { attributes.set(name, String(value)); if (name === 'style') this.style = { retained: String(value) }; },
    removeAttribute(name) { attributes.delete(name); if (name === 'style') this.style = {}; },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(child => child !== this); this.parentNode = null; },
    get firstElementChild() { return this.children[0] || null; },
    getBoundingClientRect() { return { top: kind === 'rows' ? 42 : 0, width: 119, height: 227 }; },
    querySelector(selector) {
      if (selector === '.artist-rows') return this.children.find(child => child.kind === 'rows') || null;
      return null;
    },
    querySelectorAll(selector) {
      const all = this.children.flatMap(child => [child, ...child.querySelectorAll('*')]);
      if (selector === '*') return all;
      if (selector === '.album-card') return all.filter(child => child.kind === 'card');
      if (selector === '.artist-rows, .album-row') return all.filter(child => ['rows', 'row'].includes(child.kind));
      return [];
    },
  };
  // Markup becomes a card, or a section with its rows when the grid renders an artist section.
  Object.defineProperty(node, 'innerHTML', { set(value) {
    if (!String(value).includes('artist-rows')) { this.appendChild(pinchNode('card', value)); return; }
    this.appendChild(pinchNode('section')).appendChild(pinchNode('rows'));
  } });
  return node;
}

// The real touch handlers (mobile-navigation.js) drive the real grid preview: the first frame lays out
// only a window of artists around the touched card, each two-finger move coalesces into one frame that
// resizes only the mounted union of cards, and a window resize cancels the preview and restores those
// cards, whatever the number of loaded artists.
test('BI a mobile gallery pinch models a window of artists once, then redraws only the mounted cards per move and cancels with constant work', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const pinchGesture = async (artistCount) => {
    const { context } = createRuntimeContext();
    vm.runInContext(fs.readFileSync(mobileNavigationPath, 'utf8'), context, { filename: mobileNavigationPath });
    const grid = vm.runInContext('virtualGrid', context);
    const counter = createInteractionCounter();
    const frames = new Map();
    let nextFrame = 0;
    context.scheduleBrowserAnimationFrame = (callback) => { counter.count('animationFrames'); nextFrame += 1; frames.set(nextFrame, callback); return nextFrame; };
    context.cancelBrowserAnimationFrame = frameId => frames.delete(frameId);
    context.scheduleBrowserTimeout = () => { counter.count('timers'); return 0; };
    context.clearBrowserTimeout = () => {};
    const runFrames = () => { while (frames.size) { const [id, callback] = frames.entries().next().value; frames.delete(id); callback(); } };
    // The loaded library, three albums per artist; the touched artist is in the middle.
    const sections = Array.from({ length: artistCount }, (_, index) => ({
      kind: 'artist', sectionKey: `pinch-${index}`,
      group: { artist: `Artist ${index}`, albums: Array.from({ length: 3 }, (_, album) => ({ key: `pinch-${index}-${album}`, name: `Album ${album}` })) },
    }));
    // placeSection gives every loaded section its index.
    sections.forEach((section, index) => { section.blocksData = grid.getBlocksForSection(section); section.layoutIndex = index; });
    const touched = sections[Math.floor(artistCount / 2)];
    const touchedKey = grid.getRenderedSectionKey(touched);
    const container = pinchNode('container');
    const sectionNode = container.appendChild(pinchNode('section'));
    sectionNode.setAttribute('data-virtual-section-key', touchedKey);
    const row = sectionNode.appendChild(pinchNode('rows')).appendChild(pinchNode('row'));
    const cards = touched.group.albums.map(album => row.appendChild(pinchNode('card', `${touchedKey}\u0000${album.key}`)));
    grid.containerEl = container;
    grid.scrollEl = Object.assign(pinchNode('scroll'), { clientWidth: 390, clientHeight: 640, scrollTop: 4000, scrollLeft: 0 });
    grid.topSpacerEl = pinchNode('spacer');
    grid.bottomSpacerEl = pinchNode('spacer');
    grid.totalHeight = artistCount * 300;
    grid.getAlbumCardNodeCacheKey = card => card.cacheKey;
    grid.getLayoutConfig = () => ({ renderAlbumHtml: album => album.key });
    grid.clearTouchScrollGestureTarget = () => {};
    context.document.createElement = () => pinchNode('row');
    grid.sections = countedCollection(sections, counter);
    // Touch delivery: the gallery, the window and the document.
    const listeners = new Map();
    const target = name => ({ addEventListener(type, listener) { listeners.set(`${name}:${type}`, listener); } });
    const gallery = { ...target('gallery'), dataset: {} };
    context.document.getElementById = id => (id === 'albums-scroll' ? gallery : null);
    context.document.addEventListener = target('document').addEventListener;
    Object.assign(context.window, target('window'), {
      innerWidth: 390, matchMedia: () => ({ matches: false }), AlbumHavenDevicePreferences: { read: () => 3, write() {} },
    });
    context.ensureGalleryMainState = () => ({ view: 'cards' });
    context.closeGalleryMainSurface = () => {};
    const sectionByKey = new Map(sections.map(section => [grid.getRenderedSectionKey(section), section]));
    // Touchstart (a one-shot event, not measured here) anchors the preview on the touched card.
    grid.beginPinchPreview = ({ columns }) => {
      grid._pinchPreview = {
        columns, mode: 'cards', anchorKey: cards[1].cacheKey,
        anchor: { scrollTop: 4000, offsetTop: 200, artworkInset: 0, artworkTrim: 0, artworkFraction: 0.5 },
        sectionByKey, blocksByColumns: new Map(),
        styles: new Map(), added: [], cards: new Map(), bodyHeights: new Map(), headerHeights: new Map(),
        frame: 0, density: columns, prepared: false,
      };
      return true;
    };
    context.initMobileGalleryPinch();
    const touch = scale => ({ touches: [{ identifier: 1, clientX: 195 - 60 * scale, clientY: 300 }, { identifier: 2, clientX: 195 + 60 * scale, clientY: 300 }],
      cancelable: true, preventDefault() {}, stopImmediatePropagation() {} });
    listeners.get('gallery:touchstart')(touch(1));
    const move = scale => { listeners.get('gallery:touchmove')(touch(scale)); listeners.get('gallery:touchmove')(touch(scale + 0.02)); runFrames(); };
    // The first move's frame models the 1-, 2- and 3-column layouts of a window of artists around the touched card.
    const prepare = await counter.measure(() => move(1.05));
    const moves = await counter.measure(() => { for (const scale of [1.1, 1.15, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8]) move(scale); });
    const cancel = await counter.measure(() => { listeners.get('window:resize')({ type: 'resize' }); runFrames(); });
    // Owner PINCH-01: every label the viewport can show at any column count is modeled in that window;
    // labels outside it keep their settled order. Moves and the cancel read no section.
    assert.ok(prepare.itemsVisited > 0 && prepare.itemsVisited < 7 * 20,
      'the window costs less than modeling even the small library, whatever the library size');
    assert.equal(moves.itemsVisited, 0, 'a move redraws the mounted cards without reading the library');
    assert.equal(moves.animationFrames, 9, 'each move coalesces into one frame');
    assert.equal(cancel.itemsVisited, 0);
    const counts = Object.fromEntries(Object.keys(moves).map(field => [field, prepare[field] + moves[field] + cancel[field]]));
    assert.equal(grid._pinchPreview, null, 'the resize cancels the preview');
    assert.equal(container.getAttribute('data-mobile-pinch-preview'), null);
    assert.deepEqual(cards.map(card => card.style), cards.map(() => ({})), 'the touched cards get their own styles back');
    return counts;
  };
  await measureScalePair({
    id: 'js:runtime/mobile-navigation.js#initMobileGalleryPinch',
    small: 20,
    large: 14000,
    run: pinchGesture,
    budgets: { itemsVisited: 54, animationFrames: 10, timers: 1, requests: 0, domQueries: 0, renderCommits: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});
// Owner PINCH-01 with a layout window: a pinch whose content outgrows its window (here, a window shrunk
// to the touched artist) extends it by a few sections per frame, never the loaded library, and every
// label stays modeled and ordered, inside and outside the window.
test('mobile pinch extends its layout window a few sections per frame and keeps every label ordered', () => {
  const { context } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  const step = vm.runInContext('PINCH_WINDOW_STEP', context);
  const sections = Array.from({ length: 400 }, (_, index) => ({
    kind: 'artist', sectionKey: `window-${index}`, top: index * 300, layoutIndex: index,
    group: { artist: `Artist ${index}`, albums: Array.from({ length: 3 }, (_, album) => ({ key: `window-${index}-${album}`, name: `Album ${album}` })) },
  }));
  sections.forEach((section) => { section.blocksData = grid.getBlocksForSection(section); });
  grid.sections = sections;
  grid.sectionByRenderedKey = new Map(sections.map(section => [grid.getRenderedSectionKey(section), section]));
  const touched = sections[200];
  const touchedKey = grid.getRenderedSectionKey(touched);
  const container = pinchNode('container');
  const sectionNode = container.appendChild(pinchNode('section'));
  sectionNode.setAttribute('data-virtual-section-key', touchedKey);
  const row = sectionNode.appendChild(pinchNode('rows')).appendChild(pinchNode('row'));
  const cards = touched.group.albums.map(album => row.appendChild(pinchNode('card', `${touchedKey}\u0000${album.key}`)));
  grid.containerEl = container;
  grid.scrollEl = Object.assign(pinchNode('scroll'), { clientWidth: 390, clientHeight: 640, scrollTop: 60000, scrollLeft: 0 });
  grid.topSpacerEl = pinchNode('spacer');
  grid.bottomSpacerEl = pinchNode('spacer');
  grid.totalHeight = sections.length * 300;
  grid.getAlbumCardNodeCacheKey = card => card.cacheKey;
  grid.getLayoutConfig = () => ({ renderAlbumHtml: album => album.key });
  grid.activateGalleryCoverImages = () => {};
  grid.primeVisibleCoverImages = () => {};
  context.document.createElement = () => pinchNode('row');
  const preview = {
    columns: 3, mode: 'cards', anchorKey: cards[1].cacheKey,
    anchor: { scrollTop: 60000, offsetTop: 200, artworkInset: 0, artworkTrim: 0, artworkFraction: 0.5 },
    sectionByKey: new Map([[touchedKey, touched]]), blocksByColumns: new Map(),
    styles: new Map(), added: [], cards: new Map(), bodyHeights: new Map(), headerHeights: new Map(),
    frame: 0, density: 3, prepared: false,
  };
  const probe = { ...preview, blocksByColumns: new Map() };
  grid.openPinchWindow(probe);
  assert.ok(probe.window.start < 200 && probe.window.end > 201, 'the window holds the viewport around the touched artist');
  assert.ok(probe.window.end - probe.window.start < 40, 'the window follows the viewport, not the loaded library');
  // The gesture starts with a window too small for the 1-column layout.
  grid.openPinchWindow = (item) => { item.window = { start: 200, end: 201 }; };
  grid._pinchPreview = preview;
  grid.preparePinchPreview(preview);
  delete grid.openPinchWindow;
  const preparedCards = preview.cards.size;
  preview.density = 1;
  let frames = 0;
  for (let previous = { ...preview.window }; ; previous = { ...preview.window }) {
    grid.drawPinchPreview(preview);
    frames += 1;
    assert.ok(previous.start - preview.window.start <= step && preview.window.end - previous.end <= step,
      'one frame adds at most a few sections on each side');
    if (preview.window.start === previous.start && preview.window.end === previous.end) break;
    assert.ok(frames < 10, 'the window settles once it holds the viewport');
  }
  assert.ok(frames > 1, 'the shrunken window was extended');
  assert.ok(preview.cards.size > preparedCards, 'an extension mounts the cards it brings into view');
  assert.ok(preview.window.end - preview.window.start < 40);
  const tops = sections.map(section => grid.pinchContextTop(section));
  assert.ok(tops.every((top, index) => Number.isFinite(top) && (!index || top > tops[index - 1])),
    'every label stays modeled and ordered around the window');
  for (const card of preview.cards.values()) {
    assert.match(`${card.style.left} ${card.style.top}`, /^[\d.]+(px)? [\d.]+(px)?$/);
  }
  grid.finishPinchPreview(3, { cancelled: true });
  assert.deepEqual(cards.map(card => card.style), cards.map(() => ({})));
});

// Owner 2026-12-07: expanding or folding the desktop artist tree resized the gallery by squeezing the old columns
// (cards shrank, the artist header and its separator rose) and then redrew it at the new width. The fold now moves
// every mounted card from its place in the current layout straight to its place in the final layout, frame by frame
// with the side panel's edge, as a phone pinch does: the album at the top of the view and its artist header stay put,
// cards change size only toward their final size, and a column the new width cannot hold leaves during the motion.
function createArtistTreeFoldScene({ direction, mode = 'cards', artistCount = 3, counter = null }) {
  const { context } = createRuntimeContext();
  const grid = vm.runInContext('virtualGrid', context);
  const identity = vm.runInContext('getAlbumCardNodeIdentity', context);
  const frames = [];
  context.scheduleBrowserAnimationFrame = (callback) => {
    counter?.count('animationFrames');
    frames.push(callback);
    return frames.length;
  };
  context.cancelBrowserAnimationFrame = (frameId) => { frames[frameId - 1] = null; };
  const runFrame = () => {
    const pending = frames.splice(0).filter(Boolean);
    pending.forEach(callback => callback());
    return pending.length;
  };
  const railWidth = direction === 'expand' ? { from: 64, to: 320 } : { from: 320, to: 64 };
  let rail = railWidth.from;
  context.document.documentElement = {};
  Object.assign(context.window, {
    innerWidth: 1400,
    matchMedia: () => ({ matches: false }),
    getComputedStyle: () => ({ getPropertyValue: name => (name === '--compact-rail-width' ? `${rail}px` : '') }),
  });
  context.state.view.gallery_display_mode = mode;
  // Expanding narrows the gallery from 1076 px (4 columns of 240 px) to 820 px; folding widens it back.
  const start = direction === 'expand'
    ? { clientWidth: 1080, columns: 4, cardWidth: 240 }
    : { clientWidth: 824, columns: 3, cardWidth: 264 };
  grid.columns = start.columns;
  grid.cardTrackWidth = start.cardWidth;
  // As counted by the last full layout.
  grid._largestArtistAlbumCount = 30;
  const artist = (sectionKey, count, top) => ({
    kind: 'artist', sectionKey, top, group: {
      artist: sectionKey,
      albums: Array.from({ length: count }, (_, index) => ({ key: `${sectionKey}-${index}`, name: `Album ${index}` })),
    },
  });
  // The loaded library: more artists after the ones on screen, 800 px apart.
  const sections = [artist('before', 30, 0), artist('anchored', 6, 3000), artist('after', 6, 3800),
    ...Array.from({ length: artistCount - 3 }, (_, index) => artist(`later-${index}`, 6, 4600 + index * 800))];
  sections.forEach((section, index) => { section.layoutIndex = index; section.blocksData = grid.getBlocksForSection(section); });
  grid.sections = counter
    ? require('../helpers/bounded-interaction-counter').countedCollection(sections, counter)
    : sections;
  grid.sectionByRenderedKey = new Map(sections.map(section => [grid.getRenderedSectionKey(section), section]));
  grid.totalHeight = 4600 + (artistCount - 3) * 800;
  const bodyHeight = mode === 'covers' ? 0 : 80;
  const container = pinchNode('container');
  const mountSection = (section, albums) => {
    const key = grid.getRenderedSectionKey(section);
    const node = container.appendChild(pinchNode('section'));
    node.setAttribute('data-virtual-section-key', key);
    const header = pinchNode('header');
    node.querySelector = selector => (selector === ':scope > :not(.artist-rows)' ? header
      : selector === '.artist-rows' ? node.children.find(child => child.kind === 'rows') : null);
    const row = node.appendChild(pinchNode('rows')).appendChild(pinchNode('row'));
    const cards = albums.map((album) => {
      const card = row.appendChild(pinchNode('card', `${key}\u0000${identity(album)}`));
      card.setAttribute('data-gallery-card-key', identity(album));
      card.getBoundingClientRect = function getBoundingClientRect() {
        const width = Number.parseFloat(this.style.width) || start.cardWidth;
        return { top: 142, width, height: width + bodyHeight };
      };
      return card;
    });
    return { key, node, header, cards };
  };
  const before = mountSection(sections[0], sections[0].group.albums.slice(24));
  const anchored = mountSection(sections[1], sections[1].group.albums);
  // The first visible album: the first one of the anchored artist, whose header is 100 px below the top.
  const trigger = pinchNode('trigger');
  trigger.setAttribute('data-album-key', sections[1].group.albums[0].key);
  trigger.closest = selector => (selector === '.album-card' ? anchored.cards[0]
    : selector === '[data-virtual-section-key]' ? anchored.node : null);
  const containerQuery = container.querySelectorAll.bind(container);
  container.querySelectorAll = selector => (
    selector === '[data-open-tracklist="1"][data-album-key]' ? [trigger] : containerQuery(selector));
  grid.containerEl = container;
  grid.scrollEl = Object.assign(pinchNode('scroll'), {
    clientWidth: start.clientWidth, clientHeight: 700, scrollTop: 2900, scrollLeft: 0,
  });
  container.getBoundingClientRect = () => ({ top: -grid.scrollEl.scrollTop, width: start.clientWidth - 4, height: 4600 });
  grid.topSpacerEl = pinchNode('spacer');
  grid.bottomSpacerEl = pinchNode('spacer');
  grid.hasMeasurableScrollSurface = () => true;
  grid.getAlbumCardNodeCacheKey = card => card.cacheKey;
  grid.getLayoutConfig = () => ({ renderAlbumHtml: album => album.key });
  grid.activateGalleryCoverImages = () => {};
  grid.primeVisibleCoverImages = () => {};
  grid.clearTouchScrollGestureTarget = () => {};
  grid.scheduleSettledMeasurement = () => {};
  grid.isScrollSettled = true;
  context.document.createElement = () => pinchNode('row');
  const anchor = {
    scrollLeft: 0, scrollTop: 2900, albumKey: sections[1].group.albums[0].key, albumName: 'Album 0', albumYear: '',
    triggerKind: 'artbox', anchorBox: 'card', sectionOccurrenceKey: anchored.key, offsetTop: 142,
  };
  grid.captureScrollAnchor = () => ({ ...anchor });
  const cardPlace = (card) => {
    const [x, y] = [card.style.left, card.style.top].map(Number.parseFloat);
    return { x, top: Number(grid._pinchPreview.contentOffset) + y - grid.scrollEl.scrollTop, width: Number.parseFloat(card.style.width) };
  };
  return {
    context, grid, frames, runFrame, railWidth, setRail: (value) => { rail = value; }, before, anchored, start, cardPlace,
  };
}

for (const direction of ['expand', 'fold']) {
  test(`desktop artist-tree ${direction} moves cards continuously to the final layout and keeps the anchored album and its artist header still`, () => {
    const scene = createArtistTreeFoldScene({ direction });
    const { grid, anchored, before, railWidth, start } = scene;
    // The final layout is the one the settled reflow draws at the new width.
    const finalWidth = start.clientWidth - 4 + railWidth.from - railWidth.to;
    const final = grid.resolveColumnGeometry(finalWidth);
    assert.equal(final.columns, direction === 'expand' ? 3 : 4, 'the new width holds one column fewer or more');

    grid.onArtistTreeToggleStarting({ detail: { folded: direction === 'fold', railWidth } });
    assert.ok(grid._pinchPreview, 'the toggle starts a continuous fold preview');
    const headerTop = () => (
      Number(grid._pinchPreview.contentOffset) + Number.parseFloat(anchored.header.style.top) - grid.scrollEl.scrollTop);
    assert.ok(Math.abs(headerTop() - 100) <= 0.001, 'the first drawn frame matches the current layout');
    const samples = [];
    const steps = [0, 0.1, 0.3, 0.5, 0.7, 0.9, 1];
    steps.forEach((step, index) => {
      scene.setRail(railWidth.from + (railWidth.to - railWidth.from) * step);
      assert.equal(scene.runFrame(), 1, 'one frame per animation frame while the panel edge moves');
      if (index === 0) {
        grid.buildPinchLayout = () => { throw new Error('A fold frame rebuilt the layout.'); };
        grid.getBlocksForSection = () => { throw new Error('A fold frame regrouped the library.'); };
      }
      samples.push({
        header: headerTop(),
        anchor: scene.cardPlace(anchored.cards[0]),
        moved: anchored.cards.map(scene.cardPlace),
        previous: before.cards.map(scene.cardPlace),
      });
    });
    const finalCardWidth = Math.min(final.cardTrackWidth, (finalWidth - (final.columns - 1) * grid.columnGap) / final.columns);
    const toward = (now, then, end) => Math.abs(end - now) <= Math.abs(end - then) + 0.001;
    samples.forEach((sample, index) => {
      assert.ok(Math.abs(sample.header - 100) <= 0.001, `frame ${index}: the artist header never moves`);
      assert.ok(Math.abs(sample.anchor.top - 142) <= 0.001, `frame ${index}: the anchored album never moves`);
      const low = Math.min(start.cardWidth, finalCardWidth) - 0.001;
      const high = Math.max(start.cardWidth, finalCardWidth) + 0.001;
      assert.ok(sample.anchor.width >= low && sample.anchor.width <= high,
        `frame ${index}: cards stay between their current and final size, never squeezed below both`);
      const galleryWidth = start.clientWidth - 4 + (railWidth.from - railWidth.to) * steps[index];
      sample.moved.concat(sample.previous).forEach((place) => {
        assert.ok(place.x >= 0 && place.x + place.width <= galleryWidth + 0.001, `frame ${index}: every card fits the moving gallery`);
      });
      if (!index) return;
      const previous = samples[index - 1];
      assert.ok(toward(sample.anchor.width, previous.anchor.width, finalCardWidth),
        `frame ${index}: card width moves only toward its final size`);
      sample.previous.forEach((place, card) => {
        assert.ok(toward(place.top, previous.previous[card].top, samples.at(-1).previous[card].top),
          `frame ${index}: the albums above move only toward their final rows`);
      });
    });
    // The last frame is the final layout: the extra column has left (or the new one has filled) during the motion.
    samples.at(-1).moved.forEach((place, index) => {
      assert.ok(Math.abs(place.x - (index % final.columns) * (finalCardWidth + grid.columnGap)) <= 0.001);
      assert.ok(Math.abs(place.width - finalCardWidth) <= 0.001);
    });

    const settlements = [];
    grid.applyArtistTreeSettlement = (resizeOptions, preservedAnchor) => {
      settlements.push({ previewOpen: Boolean(grid._pinchPreview), preservedAnchor });
    };
    grid.onArtistTreeSettled();
    assert.equal(grid._pinchPreview, null);
    assert.deepEqual(settlements.map(settlement => settlement.previewOpen), [false],
      'the settled reflow runs once, on the restored DOM');
    assert.equal(settlements[0].preservedAnchor.offsetTop, 142,
      'the settled reflow keeps the same album where the motion left it');
    assert.equal(scene.runFrame(), 0, 'no frame is drawn after the panel settles');
    anchored.cards.concat(before.cards).forEach((card) => {
      assert.deepEqual(card.style, {}, 'every card gets its own styles back');
    });
  });
}

// The toggle (a one-shot event, not measured here) lays out a window of artists around the anchored album; each
// frame of the motion then redraws only the mounted cards, whatever the number of loaded artists, and the loop
// stops when the panel settles.
test('BI an artist-tree fold redraws only the mounted cards on each frame at production scale', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const foldFrames = async (artistCount) => {
    const counter = createInteractionCounter();
    const scene = createArtistTreeFoldScene({ direction: 'expand', artistCount, counter });
    scene.grid.onArtistTreeToggleStarting({ detail: { folded: false, railWidth: scene.railWidth } });
    const frames = await counter.measure(() => {
      for (const step of [0.1, 0.3, 0.5, 0.7, 0.9, 1]) {
        scene.setRail(64 + 256 * step);
        scene.runFrame();
      }
    });
    scene.grid.applyArtistTreeSettlement = () => {};
    scene.grid.onArtistTreeSettled();
    assert.equal(scene.runFrame(), 0, 'the loop stops when the panel settles');
    return frames;
  };
  await measureScalePair({
    id: 'js:runtime/virtual-artist-grid.js#VirtualArtistGrid.scheduleArtistTreeFoldFrame',
    small: 20,
    large: 14000,
    run: foldFrames,
    budgets: { itemsVisited: 0, animationFrames: 6, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('desktop artist-tree fold keeps the settled reflow alone when it cannot animate', () => {
  for (const variant of ['instant', 'reduced-motion', 'phone', 'list', 'touch']) {
    const scene = createArtistTreeFoldScene({ direction: 'expand' });
    const { context, grid } = scene;
    if (variant === 'reduced-motion') {
      context.window.matchMedia = query => ({ matches: query === '(prefers-reduced-motion: reduce)' });
    }
    if (variant === 'phone') context.window.innerWidth = 800;
    if (variant === 'list') context.state.view.gallery_display_mode = 'list';
    if (variant === 'touch') grid._touchScrollGestureActive = true;
    grid.onArtistTreeToggleStarting({
      detail: variant === 'instant' ? { folded: false } : { folded: false, railWidth: scene.railWidth },
    });
    assert.ok(!grid._pinchPreview, `${variant}: no preview`);
    assert.equal(scene.frames.length, 0, `${variant}: no frame loop`);
    assert.equal(grid._artistTreeReflowAnchor.offsetTop, 142, `${variant}: the settled reflow still keeps the anchor`);
  }
});

test('desktop artist-tree toggled again mid-motion restores the DOM before capturing the next anchor', () => {
  const scene = createArtistTreeFoldScene({ direction: 'expand' });
  const { grid, anchored } = scene;
  grid.onArtistTreeToggleStarting({ detail: { folded: false, railWidth: scene.railWidth } });
  scene.setRail(150);
  scene.runFrame();
  const first = grid._pinchPreview;
  // The next anchor is the one the folds in a row keep (owner 2026-12-12), or a fresh capture; either is read off
  // the restored DOM.
  const restoredWhenCaptured = [];
  for (const method of ['resumeArtistTreeFoldAnchor', 'captureScrollAnchor']) {
    const choose = grid[method];
    grid[method] = (options) => {
      restoredWhenCaptured.push(anchored.cards.every(card => !card.style.left && !card.style.top));
      return choose.call(grid, options);
    };
  }
  grid.onArtistTreeToggleStarting({ detail: { folded: true, railWidth: { from: 150, to: 64 } } });
  assert.ok(restoredWhenCaptured.length > 0);
  assert.ok(restoredWhenCaptured.every(Boolean));
  assert.notEqual(grid._pinchPreview, first);
});

test('a resize at the top of the gallery renders its new layout once, and further down keeps its card', () => {
  // SEARCH-SCAN-001P: revealing a search result resized the grid at the top and rendered the new layout a second
  // time to restore an anchor that had nothing above it to shift.
  const { context, scrollEl } = createRuntimeContext();
  const virtualGrid = vm.runInContext('virtualGrid', context);
  const calls = [];
  virtualGrid.captureScrollAnchor = () => {
    calls.push('capture');
    return { albumKey: 'visible-release', scrollTop: scrollEl.scrollTop };
  };
  virtualGrid.recalculate = () => { calls.push('recalculate'); };
  virtualGrid.render = () => { calls.push('render'); };
  virtualGrid.scheduleMeasureRows = () => { calls.push('measure'); };
  virtualGrid.measureRenderedRows = () => {};
  virtualGrid.stabilizeScrollAfterMeasurement = anchor => { calls.push(`stabilize:${anchor.albumKey}`); };

  scrollEl.scrollTop = 0;
  virtualGrid.onResize();
  assert.deepEqual(calls, ['recalculate', 'render', 'measure']);

  calls.length = 0;
  scrollEl.scrollTop = 3600;
  virtualGrid.onResize();
  assert.deepEqual(calls, [
    'capture',
    'recalculate',
    'render',
    'measure',
    'stabilize:visible-release',
    'render',
    'stabilize:visible-release',
  ]);
});

test('Separate Split Albums puts splits typed split, unknown or not at all under one Split Albums heading', () => {
    const { context } = createRuntimeContext();
    const virtualGrid = vm.runInContext('virtualGrid', context);
    virtualGrid.columns = 3;
    const split = (name, type_key) => ({ key: `lantern choir / paper lanterns::${name}`, name, artist_relationship: 'owned', is_split_album: true, ...(type_key ? { type_key } : {}) });
    const owned = { key: 'lantern choir::harbour', name: 'Harbour', type_key: 'studio', artist_relationship: 'owned' };
    const typed = split('Typed', 'split');
    const unknown = split('Unknown', 'unknown');
    const waiting = split('Waiting');
    const live = split('Live one', 'live');
    context.state.gallery.mainState = { ...context.state.gallery.mainState, splitAlbums: 'separate' };
    const blocks = JSON.parse(JSON.stringify(virtualGrid.getBlocksForSection({ group: { albums: [owned, typed, unknown, waiting, live] } })));
    assert.deepEqual(blocks.filter((block) => block.kind === 'subheading').map((block) => [block.title, block.count]),
        [['Studio Albums', 1], ['Live Split', 1], ['Split Albums', 3]]);
    assert.deepEqual(blocks.at(-1).albums.map((album) => album.name), ['Typed', 'Unknown', 'Waiting']);
});

test('gallery cards name an edition only beside another edition of the album, and two editions stay two cards', () => {
  const { context } = createRuntimeContext();
  const plain = { key: 'example band::quiet harbour::1994', name: 'Quiet Harbour', album_artist: 'Example Band', year: 1994 };
  const tagged = { ...plain, key: 'example band::quiet harbour::1994::deluxe edition', edition: 'Deluxe Edition' };
  const corrected = { ...plain, key: 'example band::quiet harbour (2011 remaster)::1994', name: 'Quiet Harbour (2011 Remaster)',
    display_title: 'Quiet Harbour', display_edition: '2011 Remaster' };
  const cards = [plain, tagged, corrected].map((album) => context.albumCardHtml(album));
  const shown = (html) => html.replace(/<[^>]*>/g, ' ');
  for (const card of cards) {
    assert.match(shown(card), /Quiet Harbour/);
    assert.doesNotMatch(shown(card), /Deluxe|Remaster/);
  }
  const identities = cards.map((card) => /data-gallery-card-key="([^"]+)"/.exec(card)[1]);
  assert.equal(new Set(identities).size, 3, 'each edition keeps a card of its own');
  // The library holds another edition: the card names its own, dimmed after the title, and its open control says it.
  for (const displayMode of ['cards', 'list']) {
    const beside = context.albumCardHtml({ ...corrected, card_edition: '2011 Remaster' }, { displayMode });
    assert.match(beside, /<span class="gallery-card__title-name">Quiet Harbour<\/span> <span class="gallery-artist-romanized gallery-card__edition">\(2011 Remaster\)<\/span>/);
    assert.match(beside, /aria-label="Quiet Harbour \(2011 Remaster\)"/);
  }
  const named = context.albumCardHtml({ ...corrected, display_title: '', card_edition: '2011 Remaster' });
  assert.doesNotMatch(named, /gallery-card__edition/, 'a title that still names it says it once');
  assert.notEqual(context.getAlbumCardRenderKey(corrected), context.getAlbumCardRenderKey({ ...corrected, card_edition: '2011 Remaster' }));
});
