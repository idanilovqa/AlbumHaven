const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');

function loadModalHelpers(overrides = {}) {
  const elements = {};
  const context = {
    state: {
      view: { primary_artist_groups: [], family_artist_groups: [], artist_groups: [] },
      lightbox: {},
    },
    document: {
      body: { appendChild() {}, classList: { add() {}, remove() {} } },
      createElement: () => ({}),
      getElementById: (id) => elements[id] || null,
    },
    window: {},
    console,
    URL,
    URLSearchParams,
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(
    fs.readFileSync(path.join(runtime, 'modal-and-overlay-helpers.js'), 'utf8'),
    context,
  );
  Object.assign(context, overrides);
  return { context, elements };
}

function loadTrackHelpers() {
  class Element {
    constructor(index) { this.index = index; }
    getAttribute(name) { return name === 'data-selected-cover-index' ? String(this.index) : ''; }
  }
  const album = { key: 'first', name: 'First' };
  const context = { state: { ui: {} }, document: {}, window: {}, console, HTMLElement: Element };
  vm.createContext(context);
  vm.runInContext(
    fs.readFileSync(path.join(runtime, 'track-modal-lightbox-helpers.js'), 'utf8'),
    context,
  );
  context.resolveTrackModalActionAlbum = () => album;
  context.getAlbumPathSignature = () => 'first';
  context.getAlbumIdentity = () => 'first';
  return { context, Element };
}

test('lightbox expands each album in saved cover order and keeps unavailable slots', () => {
  const first = {
    key: 'first',
    name: 'First',
    selected_covers_loaded: true,
    selected_covers: [
      { selection_id: 'front', image_url: '/cover?selection_id=front' },
      { selection_id: 'back', image_url: '/cover?selection_id=back' },
      { selection_id: 'insert', unavailable: true },
    ],
  };
  const second = { key: 'second', name: 'Second' };
  const { context } = loadModalHelpers({
    albumHasDisplayCover: () => true,
    getAlbumPathSignature: (album) => album.key,
    buildAlbumLightboxCoverUrl: (album) => `/full/${album.key}`,
    buildAlbumDisplayCoverUrl: (album) => `/preview/${album.key}`,
    resolveAlbumDetailsCoverSlots: (album) => (album.selected_covers || []).map((slot) => ({
      selectionId: slot.selection_id,
      imageUrl: slot.image_url || '',
      unavailable: slot.unavailable === true || !slot.image_url,
    })),
  });
  context.state.view.artist_groups = [{ albums: [first, second] }];
  const savedOrder = first.selected_covers.map((slot) => slot.selection_id);

  const items = JSON.parse(JSON.stringify(context.getLightboxGalleryItems()));

  assert.deepEqual(items.map((item) => item.key), [
    'first',
    'first::selected-cover:1',
    'first::selected-cover:2',
    'second',
  ]);
  assert.deepEqual(items.map((item) => item.src), [
    '/cover?selection_id=front',
    '/cover?selection_id=back',
    '',
    '/full/second',
  ]);
  assert.equal(items[2].unavailable, true);
  assert.deepEqual(first.selected_covers.map((slot) => slot.selection_id), savedOrder);
});

test('unavailable lightbox slots show an error instead of substituting another cover', () => {
  const image = {
    hidden: false,
    src: '',
    alt: '',
    style: {},
    dataset: {},
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute() {},
    removeAttribute(name) { if (name === 'src') this.src = ''; },
  };
  const loading = { hidden: true };
  const error = { hidden: true };
  const status = { textContent: '' };
  const retry = { hidden: true, textContent: '' };
  const overlay = { style: {}, dataset: {} };
  const { context, elements } = loadModalHelpers();
  Object.assign(elements, {
    'image-lightbox': overlay,
    'image-lightbox-image': image,
    'image-lightbox-loading': loading,
    'image-lightbox-error': error,
    'image-lightbox-status': status,
    'image-lightbox-retry': retry,
  });
  context.state.lightbox.items = [{
    key: 'first::selected-cover:2',
    src: '',
    previewSrc: '',
    unavailable: true,
    alt: 'Cover 3 unavailable',
  }];

  assert.equal(context.showLightboxItem(0), true);
  assert.equal(context.state.lightbox.currentIndex, 0);
  assert.equal(error.hidden, false);
  assert.equal(status.textContent, 'Cover could not be loaded.');
  assert.equal(image.src, '');
});

test('Album Details opens the lightbox at the displayed selected-cover index', () => {
  const { context, Element } = loadTrackHelpers();
  const items = [
    { key: 'first', src: '/cover?selection_id=front' },
    { key: 'first::selected-cover:1', src: '/cover?selection_id=back' },
  ];

  assert.equal(context.getTrackModalLightboxSourceAlbumKey(new Element(0)), 'first');
  assert.equal(
    context.getTrackModalLightboxSourceAlbumKey(new Element(1)),
    'first::selected-cover:1',
  );
  assert.equal(
    context.getLightboxOpeningIndex(items, '/cover?selection_id=back', 'first'),
    1,
  );
});

test('full-size selected-cover navigation stays small, transparent and frameless', () => {
  const css = fs.readFileSync(
    path.join(runtime, '../../css/runtime/track-modal-and-lightbox.css'),
    'utf8',
  );
  assert.match(
    css,
    /\.image-lightbox-nav\s*\{[^}]*width:\s*32px[^}]*height:\s*32px[^}]*border:\s*0[^}]*background:\s*transparent/s,
  );
  assert.match(css, /\.image-lightbox-nav svg\s*\{[^}]*width:\s*18px[^}]*height:\s*18px/s);
});

// Owner 2026-12-11 (Sandbox1, phone width): "In full size, when user lists album art and arrives at the last one there
// should be no > arrow, the same on the first - no < arrow". Stepping never wraps, so an arrow past an end led nowhere.
test('the full-size viewer shows no arrow past its first or last picture', () => {
  const { context, elements } = loadModalHelpers();
  const arrow = () => ({ hidden: true, disabled: true });
  elements['image-lightbox-prev'] = arrow();
  elements['image-lightbox-next'] = arrow();
  const arrowsAt = (count, currentIndex) => {
    context.state.lightbox.items = Array.from({ length: count }, (_value, index) => ({ key: `cover-${index}` }));
    context.state.lightbox.currentIndex = currentIndex;
    context.updateLightboxNavState();
    const shown = (button) => !button.hidden && !button.disabled;
    return { previous: shown(elements['image-lightbox-prev']), next: shown(elements['image-lightbox-next']) };
  };

  assert.deepEqual(arrowsAt(3, 0), { previous: false, next: true }, 'the first picture has no previous arrow');
  assert.deepEqual(arrowsAt(3, 1), { previous: true, next: true });
  assert.deepEqual(arrowsAt(3, 2), { previous: true, next: false }, 'the last picture has no next arrow');
  assert.deepEqual(arrowsAt(1, 0), { previous: false, next: false }, 'one picture has neither');
});

// Owner 2026-12-11: "I saw spinners when I were looking at all the dragonland art via < >". The viewer, with the real
// modal helpers and full-size art planner, opened on an album whose `count` covers no artbox shows.
function loadSteppingViewer(count, { pageImages = [], saveData = false, wrapItems = (items) => items } = {}) {
  const requests = [];
  const idle = [];
  const keydown = [];
  class FakeImage {
    set src(value) { this._src = value; if (value) requests.push(value); }
    get src() { return this._src || ''; }
    removeAttribute(name) { if (name === 'src') this._src = ''; }
    decode() { return Promise.resolve(); }
  }
  const element = (extra = {}) => ({
    hidden: true, disabled: false, src: '', alt: '', style: {}, dataset: {},
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute() {}, addEventListener() {},
    removeAttribute(name) { if (name === 'src') this.src = ''; },
    ...extra,
  });
  const { context, elements } = loadModalHelpers({
    Image: FakeImage,
    navigator: { connection: { saveData } },
    requestIdleCallback: (callback) => { idle.push(callback); return idle.length; },
    cancelIdleCallback: (id) => { idle[id - 1] = null; },
    scheduleBrowserTimeout: () => 0,
    clearBrowserTimeout() {},
  });
  context.document.images = pageImages;
  context.document.baseURI = 'http://app.test/';
  context.document.addEventListener = (type, listener) => { if (type === 'keydown') keydown.push(listener); };
  vm.runInContext(fs.readFileSync(path.join(runtime, 'track-modal-lightbox-helpers.js'), 'utf8'), context);
  Object.assign(elements, {
    'image-lightbox': element({ hidden: false }),
    'image-lightbox-image': element(),
    'image-lightbox-loading': element(),
    'image-lightbox-error': element(),
    'image-lightbox-status': element(),
    'image-lightbox-retry': element(),
    'image-lightbox-prev': element(),
    'image-lightbox-next': element(),
    'track-modal': element(),
  });
  context.state.lightbox.items = wrapItems(Array.from({ length: count }, (_value, index) => ({
    key: `dragonland::selected-cover:${index}`,
    src: `/cover?selection_id=art-${index}`,
    previewSrc: `/cover?selection_id=art-${index}&size=480`,
    alt: `Album cover ${index + 1} of ${count}`,
  })));
  context.attachModalEvents();
  const settle = async () => {
    for (let pass = 0; pass < 4; pass += 1) {
      await new Promise((resolve) => setImmediate(resolve));
      idle.splice(0).forEach((callback) => callback?.());
    }
  };
  // Loads every picture requested, then every preload that started once those were idle.
  const loadAll = async () => {
    for (let round = 0; round < 2; round += 1) {
      for (const image of [...context.__images]) image.onload?.();
      await settle();
    }
  };
  const frame = () => ({
    spinner: !elements['image-lightbox-loading'].hidden,
    blank: elements['image-lightbox-image'].hidden || !elements['image-lightbox-image'].src,
    src: elements['image-lightbox-image'].src,
  });
  const press = (key) => keydown.at(-1)({ key, preventDefault() {} });
  return { context, elements, requests, settle, loadAll, frame, press };
}

function trackImages(context) {
  context.__images = [];
  const Base = context.Image;
  context.Image = class extends Base {
    constructor() { super(); context.__images.push(this); }
  };
}

test('a picture the viewer steps to shows its decoded preview, never a spinner or an empty frame', async () => {
  const onPage = { complete: true, naturalWidth: 480, currentSrc: 'http://app.test/cover?selection_id=art-1&size=480', getAttribute: () => null };
  const viewer = loadSteppingViewer(3, { pageImages: [onPage], saveData: true });
  trackImages(viewer.context);
  viewer.context.state.lightbox.openingPreview = { src: '/cover?selection_id=art-0', preview: 'blob:front' };
  viewer.context.showLightboxItem(0);
  assert.deepEqual(viewer.frame(), { spinner: false, blank: false, src: 'blob:front' });

  viewer.press('ArrowRight');
  assert.deepEqual(viewer.frame(), { spinner: false, blank: false, src: onPage.currentSrc },
    'a cover whose preview is on the page shows it scaled up');
  await viewer.loadAll();
  assert.equal(viewer.frame().src, '/cover?selection_id=art-1', 'then its full size');

  viewer.press('ArrowRight');
  assert.deepEqual(viewer.frame(), { spinner: false, blank: false, src: '/cover?selection_id=art-1' },
    'no preview of it has loaded: the picture on screen stays while its 480 preview and full size load');
  assert.ok(viewer.requests.includes('/cover?selection_id=art-2&size=480'), 'its smallest cached size is requested');
  await viewer.loadAll();
  assert.deepEqual(viewer.frame(), { spinner: false, blank: false, src: '/cover?selection_id=art-2' });
});

test('the viewer preloads the full size of the next and previous picture only, and drops them on close', async () => {
  const viewer = loadSteppingViewer(6);
  trackImages(viewer.context);
  viewer.context.state.lightbox.openingPreview = { src: '/cover?selection_id=art-0', preview: 'blob:front' };
  viewer.context.showLightboxItem(2);
  await viewer.settle();
  const fullSizes = () => viewer.requests.filter((url) => !url.includes('size='));
  assert.deepEqual(fullSizes(), ['/cover?selection_id=art-2', '/cover?selection_id=art-3', '/cover?selection_id=art-1']);
  assert.ok(viewer.context.__images.filter((image) => image.fetchPriority).every((image) => image.fetchPriority === 'low'));
  await viewer.loadAll();

  viewer.press('ArrowRight');
  assert.deepEqual(viewer.frame(), { spinner: false, blank: false, src: '/cover?selection_id=art-3' },
    'the preloaded next picture shows at once, full size');
  await viewer.settle();
  assert.deepEqual(fullSizes().slice(3), ['/cover?selection_id=art-4'], 'only the new neighbour; art-2 is kept decoded');

  viewer.press('ArrowLeft');
  assert.deepEqual(viewer.frame(), { spinner: false, blank: false, src: '/cover?selection_id=art-2' });
  await viewer.settle();
  assert.deepEqual(fullSizes().slice(4), ['/cover?selection_id=art-1'], 'stepping back requests only its new neighbour');
  await viewer.loadAll();

  const mark = viewer.context.__images.length;
  viewer.press('ArrowRight');
  viewer.press('ArrowRight');
  await viewer.settle();
  const inFlight = viewer.context.__images.slice(mark).filter((image) => image.fetchPriority === 'low' && image.src);
  assert.ok(inFlight.length > 0 && inFlight.length <= 2, `at most two preloads in flight (${inFlight.length})`);
  viewer.context.closeImageLightbox();
  assert.deepEqual(inFlight.map((image) => image.src), inFlight.map(() => ''), 'close cancels the preloads in flight');
});

test('Album Details keeps its decoded full-size art through the viewer, and only the viewer neighbours are dropped', async () => {
  const viewer = loadSteppingViewer(8);
  trackImages(viewer.context);
  viewer.context.planFullSizeArtPreload(['/cover?selection_id=art-0', '/cover/second?v=1']);
  await viewer.loadAll();
  viewer.context.state.lightbox.openingPreview = { src: '/cover?selection_id=art-0', preview: 'blob:front' };
  viewer.context.showLightboxItem(0);
  viewer.press('ArrowRight');
  viewer.press('ArrowRight');
  await viewer.settle();
  viewer.context.closeImageLightbox();
  await viewer.settle();
  assert.equal(viewer.context.claimFullSizeArtPreload('/cover/second?v=1')?.decoded, true, 'the second artbox stays decoded');
  assert.equal(viewer.context.claimFullSizeArtPreload('/cover?selection_id=art-3'), null, 'a viewer neighbour is dropped');
});

test('the viewer preloads nothing on a Save-Data connection', async () => {
  const viewer = loadSteppingViewer(6, { saveData: true });
  trackImages(viewer.context);
  viewer.context.state.lightbox.openingPreview = { src: '/cover?selection_id=art-2', preview: 'blob:front' };
  viewer.context.showLightboxItem(2);
  await viewer.settle();
  assert.deepEqual(viewer.requests, ['/cover?selection_id=art-2'], 'only the picture shown');
});

test('bounded interaction: stepping the full-size viewer preloads two neighbours, whatever the album holds', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  await measureScalePair({
    id: 'js:runtime/track-modal-lightbox-helpers.js#attachModalEvents',
    small: 5,
    large: 5000,
    budgets: { itemsVisited: 8, requests: 2 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
    async run(covers) {
      const counter = createInteractionCounter();
      const viewer = loadSteppingViewer(covers, { wrapItems: (items) => countedCollection(items, counter) });
      trackImages(viewer.context);
      viewer.context.state.lightbox.openingPreview = { src: '/cover?selection_id=art-0', preview: 'blob:front' };
      viewer.context.showLightboxItem(0);
      await viewer.loadAll();
      const before = viewer.requests.length;
      const measured = await counter.measure(async () => {
        for (const step of [1, 2]) {
          viewer.press('ArrowRight');
          assert.deepEqual(viewer.frame(), { spinner: false, blank: false, src: `/cover?selection_id=art-${step}` },
            'each step shows the preloaded full size at once');
          await viewer.loadAll();
        }
      });
      for (let request = before; request < viewer.requests.length; request += 1) counter.count('requests');
      return { ...measured, requests: viewer.requests.length - before };
    },
  });
});
