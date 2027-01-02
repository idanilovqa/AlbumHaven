const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const vm = require('node:vm');

test('atomic modal snapshot preserves exact defaults and captures mobile readiness together', async () => {
  const { TrackModal } = await import('../e2e/poms/trackModal.js');
  const textNode = (textContent) => ({ textContent });
  const row = { querySelector: (selector) => selector === '[data-track-title]'
    ? { getAttribute: () => 'First' } : textNode('1.') };
  const header = {
    querySelector: () => textNode('Source'),
    querySelectorAll: () => [],
    getAttribute: () => 'default',
  };
  const dialog = {
    hidden: false,
    getBoundingClientRect: () => ({ width: 400, height: 600 }),
    classList: { contains: () => true },
    closest: () => ({ querySelector: () => textNode('Artist · 2000') }),
    querySelector: (selector) => ({
      '.album-details-header': header,
      '.album-track-table__total': textNode('1 track'),
    })[selector] || null,
    querySelectorAll: () => [row],
  };
  const emptyArtbox = { hidden: false, getBoundingClientRect: () => ({ width: 100, height: 100 }) };
  const document = {
    querySelector: (selector) => ({
      '#track-modal-title': textNode('Source'),
      '#track-modal-footer': textNode('Footer'),
      '#track-modal-cover .album-artbox[data-album-artbox-state="empty"]': emptyArtbox,
    })[selector] || null,
    querySelectorAll: (selector) => selector.includes('play-track-button') ? [{}] : [],
  };
  const modal = Object.create(TrackModal.prototype);
  modal.dialog = {
    evaluate: (callback, selectors) => vm.runInNewContext(`(${callback})(dialog, selectors)`, {
      dialog, selectors, document, HTMLImageElement: class {},
      getComputedStyle: () => ({ visibility: 'visible' }),
    }),
  };
  const plain = (value) => JSON.parse(JSON.stringify(value));
  assert.deepEqual(plain(await modal.readExactAlbumDetailsSnapshot()), {
    title: 'Source', trackRowCount: 1, trackTitles: ['First'], displayedTrackNumbers: [1],
  });
  const snapshot = await modal.readExactAlbumDetailsSnapshot({ includeSummary: true });
  assert.equal(snapshot.visible, true);
  assert.equal(snapshot.loading, false);
  assert.deepEqual(plain(snapshot.summary), {
    title: 'Source', subtitle: 'Artist · 2000', footer: 'Footer', total: '1 track',
    playButtons: 1, trackRows: 1, coverLoaded: false,
    coverPlaceholderVisible: true, coverReady: true,
  });
  const originalQuerySelector = document.querySelector;
  document.querySelector = (selector) => {
    if (selector === modal.coverPlaceholderSelector) return null;
    if (selector === modal.missingArtboxSelector) return emptyArtbox;
    return originalQuerySelector(selector);
  };
  const missing = await modal.readExactAlbumDetailsSnapshot({ includeSummary: true });
  assert.equal(missing.summary.coverLoaded, false);
  assert.equal(missing.summary.coverPlaceholderVisible, true);
  assert.equal(missing.summary.coverReady, true);
});

test('interactive summary returns one coherent ready snapshot for the expected album', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const summary = { title: 'Artist - Source - 2000', trackRows: 15, playButtons: 15 };
  const snapshots = [
    { visible: false, loading: false, summary },
    { visible: true, loading: true, summary },
    { visible: true, loading: false, summary: { ...summary, trackRows: 0 } },
    { visible: true, loading: false, summary: { ...summary, playButtons: 0 } },
    { visible: true, loading: false, summary: { ...summary, title: 'Wrong album' } },
    { visible: true, loading: false, summary },
  ];
  let reads = 0;
  const actions = new TrackModalActions({
    async readExactAlbumDetailsSnapshot(options) {
      assert.equal(options.includeSummary, true);
      assert.ok(reads < snapshots.length, 'must not reread after the coherent ready snapshot');
      return snapshots[reads++];
    },
  });
  actions.waitForReady = async () => {};
  actions.readSummary = () => { throw new Error('separate summary read races loading'); };
  const result = await actions.waitForInteractiveSummary({
    expectedTitle: summary.title,
    timeout: 5000,
  });
  assert.equal(result, summary);
  assert.equal(reads, snapshots.length);
});

// An open album regrouped into several albums asks which one to open; the old notice-and-close journey is gone.
test('TrackModalActions exposes the regrouped-album chooser journey instead of the changed-album notice', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');

  assert.equal(typeof TrackModalActions.prototype.chooseRegroupedAlbum, 'function');
  assert.equal(TrackModalActions.prototype.watchForChangedAlbumNotice, undefined);
  assert.equal(TrackModalActions.prototype.waitForChangedAlbumNotice, undefined);
  assert.equal(TrackModalActions.prototype.waitForIdentitySplitChoices, undefined);
  assert.equal(TrackModalActions.prototype.chooseCurrentRelease, undefined);
});

test('TrackModalActions waits for one atomic exact album-details render', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  let snapshotReads = 0;
  const actions = new TrackModalActions({
    async readExactAlbumDetailsSnapshot() {
      snapshotReads += 1;
      if (snapshotReads === 1) {
        return {
          title: 'Artist • Destination • 2026',
          trackRowCount: 0,
          trackTitles: [],
          displayedTrackNumbers: [],
        };
      }
      return {
        title: 'Artist • Destination • 2026',
        trackRowCount: 2,
        trackTitles: ['First', 'Second'],
        displayedTrackNumbers: [1, 2],
      };
    },
  });
  actions.waitForReady = async () => {};
  actions.readSummary = async () => ({ trackRows: 2 });

  const summary = await actions.waitForExactAlbumDetails({
    title: 'Artist • Destination • 2026',
    trackTitles: ['First', 'Second'],
    displayedTrackNumbers: [1, 2],
  }, { timeout: 2000 });

  assert.deepEqual(summary, { trackRows: 2 });
  assert.equal(snapshotReads, 2);
});

function createLocator({ text = '', visible = true, count = 0, evaluateAll = null, attributes = {} } = {}) {
  return {
    async textContent() {
      return text;
    },
    async isVisible() {
      return visible;
    },
    async count() {
      return count;
    },
    async getAttribute(name) {
      return attributes[name] ?? null;
    },
    async evaluateAll(callback) {
      if (evaluateAll !== null) return evaluateAll;
      return callback([]);
    },
  };
}

// The Album Details cover area as a page: `cover` is the front picture, `artbox` a cover box in one state. Every
// way of reading it sees it as it is at that moment, and `afterRead` can change it once a read has finished.
function createCoverArea({ cover = null, artbox = null, afterRead = () => {} } = {}) {
  class HTMLImageElement {}
  const area = { cover, artbox, reads: [] };
  const element = (fields, Type = Object) => Object.assign(new Type(), { size: 280, visibility: 'visible' }, fields, {
    getBoundingClientRect() { return { width: this.size, height: this.size }; },
  });
  const matching = selectorList => selectorList.split(',').flatMap((selector) => {
    if (selector.includes('.track-modal-cover-visual > img')) {
      return area.cover ? [element({ complete: true, naturalWidth: 480, ...area.cover }, HTMLImageElement)] : [];
    }
    const [, state] = selector.match(/data-album-artbox-state="(\w+)"/) || [];
    return state && area.artbox?.state === state && (area.artbox.ownClass !== false || !selector.includes('.album-artbox['))
      ? [element(area.artbox)] : [];
  });
  const context = {
    HTMLImageElement,
    document: { querySelectorAll: matching, querySelector: selector => matching(selector)[0] || null },
    getComputedStyle: node => ({ visibility: node.visibility }),
  };
  const read = (kind, callback) => {
    const result = callback();
    area.reads.push(kind);
    afterRead(area);
    return result;
  };
  const run = (callback, argument) => vm.runInNewContext(`(${callback})(argument)`, { ...context, argument });
  area.page = { evaluate: async (callback, argument) => read('page', () => run(callback, argument)) };
  area.locator = selector => ({
    page: () => area.page,
    evaluateAll: async callback => read(selector, () => run(callback, matching(selector))),
    isVisible: async () => read(selector, () => matching(selector).some(node => node.size > 0 && node.visibility !== 'hidden')),
    getAttribute: async () => read(selector, () => matching(selector)[0]?.state ?? null),
  });
  return area;
}

const COVER_IMAGE = '#track-modal-cover .track-modal-cover-visual > img';
const EMPTY_ARTBOX = '#track-modal-cover .album-artbox[data-album-artbox-state="empty"]';
const MISSING_ARTBOX = '#track-modal-cover [data-album-artbox-state="empty"], #track-modal-cover [data-album-artbox-state="missing"]';

function createTrackModalStub({
  coverLoaded, noCover = false, coverCheckpoint = null, sharedEmptyArtbox = false,
  coverArea = createCoverArea({
    cover: coverLoaded ? {} : null,
    // The shared box carries its state without the artbox's own class.
    artbox: noCover ? { state: 'empty' } : sharedEmptyArtbox ? { state: 'empty', ownClass: false } : null,
  }),
}) {
  const waitCalls = [];
  const albumCoverImage = coverArea.locator(COVER_IMAGE);
  return {
    waitCalls,
    trackModal: {
      coverPlaceholderSelector: EMPTY_ARTBOX,
      missingArtboxSelector: MISSING_ARTBOX,
      detailedCoverImageSelector: COVER_IMAGE,
      dialogSelector: '#track-modal',
      loadingRowSelector: '#track-modal .track-modal-loading-row',
      trackRowSelector: '#track-modal [data-track-row-path]',
      waitForPageCondition: async (_callback, options = {}) => {
        waitCalls.push(options.timeout ?? null);
      },
      dialog: {
        locator(selector) {
          assert.equal(selector, '#track-modal-cover .track-modal-cover-visual > img');
          return albumCoverImage;
        },
      },
      detailedCoverImage: albumCoverImage,
      title: createLocator({ text: 'Neal Morse • One • 2004' }),
      subtitle: createLocator({ text: 'Neal Morse' }),
      footer: createLocator({ text: 'Total Main Album Length: 1h 19m' }),
      albumTrackTable: {
        total: createLocator({ text: 'Total Main Album Length: 1h 19m' }),
      },
      playButtons: createLocator({ count: 4 }),
      trackRows: createLocator({ count: 12 }),
      coverPlaceholder: coverArea.locator(EMPTY_ARTBOX),
      missingArtbox: coverArea.locator(MISSING_ARTBOX),
      async readDetailedCoverImageCheckpoint() {
        return coverCheckpoint;
      },
    },
  };
}

test('the cover-area stub uses the selectors of the real TrackModal', async () => {
  const { TrackModal } = await import('../e2e/poms/trackModal.js');
  const modal = Object.create(TrackModal.prototype);
  assert.deepEqual(
    [modal.detailedCoverImageSelector, modal.coverPlaceholderSelector, modal.missingArtboxSelector],
    [COVER_IMAGE, EMPTY_ARTBOX, MISSING_ARTBOX],
  );
});

for (const [name, area, expected] of [
  ['a decoded visible cover', { cover: {} }, { coverLoaded: true, coverPlaceholderVisible: false, coverReady: true }],
  ['an empty box', { artbox: { state: 'empty' } }, { coverLoaded: false, coverPlaceholderVisible: true, coverReady: true }],
  ['a missing box', { artbox: { state: 'missing' } }, { coverLoaded: false, coverPlaceholderVisible: true, coverReady: true }],
  ['a loading box', { artbox: { state: 'loading' } }, { coverLoaded: false, coverPlaceholderVisible: false, coverReady: false }],
  ['a hidden empty box', { artbox: { state: 'empty', visibility: 'hidden' } }, { coverLoaded: false, coverPlaceholderVisible: false, coverReady: false }],
  ['a collapsed missing box', { artbox: { state: 'missing', size: 0 } }, { coverLoaded: false, coverPlaceholderVisible: false, coverReady: false }],
  ['a cover still downloading', { cover: { complete: false, naturalWidth: 0 } }, { coverLoaded: false, coverPlaceholderVisible: false, coverReady: false }],
  ['a collapsed cover', { cover: { size: 0 } }, { coverLoaded: false, coverPlaceholderVisible: false, coverReady: false }],
]) {
  test(`TrackModalActions.readSummary reports ${name}`, async () => {
    const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
    const { trackModal } = createTrackModalStub({ coverArea: createCoverArea(area) });
    const { coverLoaded, coverPlaceholderVisible, coverReady } = await new TrackModalActions(trackModal).readSummary();
    assert.deepEqual({ coverLoaded, coverPlaceholderVisible, coverReady }, expected);
  });
}

// FTC-COVERS-046: the cover replaced the empty box between two reads, so each read missed the state it asked for.
test('TrackModalActions.readSummary reads a cover that replaces the empty box as one moment', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const coverArea = createCoverArea({
    artbox: { state: 'empty' },
    afterRead: (area) => { area.cover = {}; area.artbox = null; },
  });
  const { trackModal } = createTrackModalStub({ coverArea });
  const { coverLoaded, coverPlaceholderVisible, coverReady } = await new TrackModalActions(trackModal).readSummary();
  assert.deepEqual({ coverLoaded, coverPlaceholderVisible, coverReady },
    { coverLoaded: false, coverPlaceholderVisible: true, coverReady: true });
  assert.deepEqual(coverArea.reads, ['page'], 'both cover states come from one page read');
});

test('TrackModalActions recognizes a visible empty shared Artbox without placeholder text', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const { trackModal } = createTrackModalStub({ coverLoaded: false, sharedEmptyArtbox: true });
  const summary = await new TrackModalActions(trackModal).readSummary();
  assert.equal(summary.coverLoaded, false);
  assert.equal(summary.coverPlaceholderVisible, true);
  assert.equal(summary.coverReady, true);
});

test('TrackModalActions reads the visible mobile album summary', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const { trackModal } = createTrackModalStub({ coverLoaded: true });
  trackModal.mobilePage = createLocator({ visible: true });
  trackModal.mobileSummary = createLocator({ text: 'Mastodon · 2009' });
  trackModal.subtitle = createLocator({ text: '' });

  const summary = await new TrackModalActions(trackModal).readSummary();

  assert.equal(summary.subtitle, 'Mastodon · 2009');
});

test('TrackModalActions.waitForLoadedSummary accepts a modal with loaded cover art', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const { trackModal, waitCalls } = createTrackModalStub({ coverLoaded: true });

  const actions = new TrackModalActions(trackModal);
  const summary = await actions.waitForLoadedSummary({ timeout: 1234 });

  assert.deepEqual(waitCalls, [1234, 1234]);
  assert.equal(summary.coverLoaded, true);
  assert.equal(summary.coverReady, true);
});

test('TrackModalActions.waitForLoadedSummary accepts a modal with the no-cover placeholder', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const { trackModal, waitCalls } = createTrackModalStub({ coverLoaded: false, noCover: true });

  const actions = new TrackModalActions(trackModal);
  const summary = await actions.waitForLoadedSummary();

  assert.deepEqual(waitCalls, [60000, 15000]);
  assert.equal(summary.coverLoaded, false);
  assert.equal(summary.coverPlaceholderVisible, true);
  assert.equal(summary.coverReady, true);
});

test('TrackModalActions.closeIfOpen tolerates the modal closing between visibility and click', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  let visibilityReads = 0;
  let clickOptions = null;
  const actions = new TrackModalActions({
    dialog: {
      async isVisible() {
        visibilityReads += 1;
        return visibilityReads === 1;
      },
    },
    closeButton: {
      async click(options) {
        clickOptions = options;
        throw new Error('locator became hidden');
      },
    },
  });

  await actions.closeIfOpen();
  assert.deepEqual(clickOptions, { timeout: 1000 });
  assert.equal(visibilityReads, 2);
});

test('TrackModalActions reads the displayed modal cover checkpoint through its POM', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const coverCheckpoint = {
    complete: true,
    currentSrc: 'http://127.0.0.1:4173/cover/joseph?size=480',
    productionSrc: '/cover/joseph?size=480',
    naturalWidth: 480,
    naturalHeight: 480,
  };
  const { trackModal } = createTrackModalStub({ coverLoaded: true, coverCheckpoint });

  const actions = new TrackModalActions(trackModal);

  assert.deepEqual(await actions.waitForDetailedCoverImageCheckpoint(), coverCheckpoint);
});

test('TrackModalActions reads raw title and artist playback attributes', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const actions = new TrackModalActions({
    trackRowAt() {
      return {
        async getAttribute(name) {
          return name === 'data-track-row-path' ? 'signal.mp3' : '';
        },
      };
    },
    playButtonAt() {
      return {
        async getAttribute(name) {
          return {
            'data-track-title': 'Signal featuring Guest',
            'data-track-artist': 'Signal Artist',
          }[name] || '';
        },
      };
    },
  });

  assert.deepEqual(await actions.readTrackAt(0), {
    path: 'signal.mp3',
    title: 'Signal featuring Guest',
    artist: 'Signal Artist',
  });
});

test('TrackModalActions records playback timing after actionability and immediately before the real click', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const operations = [];
  const playButton = {
    async getAttribute(name) {
      return {
        'data-track-title': 'Measured Track',
        'data-track-artist': 'Measured Artist',
      }[name] || '';
    },
    async click(options = {}) {
      operations.push(options.trial ? 'actionability' : 'click');
    },
  };
  const actions = new TrackModalActions({
    trackRowAt() {
      return {
        async getAttribute(name) {
          return name === 'data-track-row-path' ? 'measured-track.mp3' : '';
        },
      };
    },
    playButtonAt() {
      return playButton;
    },
  });

  const track = await actions.playTrackAt(0, {
    async recordClickBoundary() {
      operations.push('boundary');
    },
  });

  assert.deepEqual(track, {
    path: 'measured-track.mp3',
    title: 'Measured Track',
    artist: 'Measured Artist',
  });
  assert.deepEqual(
    operations,
    ['actionability', 'boundary', 'click'],
    'the measured interval must exclude normal Playwright actionability waiting',
  );
});

test('TrackModalActions validates the exact track before installing Last.fm response waiters', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  let waiterCount = 0;
  let clickCount = 0;
  const actions = new TrackModalActions({
    page: {
      waitForResponse() {
        waiterCount += 1;
        throw new Error('response waiter must not be installed for the wrong track');
      },
    },
    trackRowAt() {
      return {
        async getAttribute(name) {
          return name === 'data-track-row-path' ? 'wrong.mp3' : '';
        },
      };
    },
    playButtonAt() {
      return {
        async getAttribute(name) {
          return name === 'data-track-title' ? 'Wrong Track' : '';
        },
        async click() {
          clickCount += 1;
        },
      };
    },
  });

  await assert.rejects(
    actions.playTrackAtAndWaitForLastfmJourney(0, { title: 'Fake Loop Source' }),
    /Expected to play "Fake Loop Source", received "Wrong Track"/,
  );
  assert.equal(waiterCount, 0);
  assert.equal(clickCount, 0);
});

test('TrackModalActions plays the named track without assuming its rendered row order', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  let clicked = false;
  const playButton = {
    async getAttribute(name) {
      if (name === 'data-track-title') return 'Fake Loop Source';
      if (name === 'data-track-artist') return 'Album Haven Last.fm Fixture';
      return '';
    },
    async click() {
      clicked = true;
    },
  };
  const actions = new TrackModalActions({
    trackRowByTitle() {
      return {
        async getAttribute(name) {
          return name === 'data-track-row-path' ? '01 - Fake Loop Source.mp3' : '';
        },
      };
    },
    playButtonByTrackTitle() {
      return playButton;
    },
  });

  const track = await actions.playTrackByTitle('Fake Loop Source');

  assert.deepEqual(track, {
    path: '01 - Fake Loop Source.mp3',
    title: 'Fake Loop Source',
    artist: 'Album Haven Last.fm Fixture',
  });
  assert.equal(clicked, true);
});

test('Last.fm journey observation keeps now-playing separate from durable completions', async () => {
  const { observeLastfmJourneyRequests } = await import('../e2e/actions/trackModalActions.js');
  const page = new EventEmitter();
  const observer = observeLastfmJourneyRequests(page);
  const request = {
    method: () => 'POST',
    url: () => 'http://127.0.0.1:4173/playback/session/now-playing',
    postDataJSON: () => ({ title: 'Owned signal' }),
  };
  try {
    page.emit('request', request);
    page.emit('response', { request: () => request, status: () => 200, json: async () => ({ ok: true }) });
    page.emit('requestfinished', request);
    await observer.stop();
    assert.deepEqual(observer.nowPlaying.map(event => event.request.title), ['Owned signal']);
    assert.equal(observer.nowPlaying[0].status, 200);
    assert.deepEqual(observer.completions, []);
    assert.deepEqual(observer.scrobbles, []);
  } finally { await observer.stop(); }
  assert.equal(page.listenerCount('request'), 0);
});

test('Last.fm journey observation preserves request order for responses published after the pause UI flips and removes every listener', async () => {
  const { observeLastfmJourneyRequests } = await import('../e2e/actions/trackModalActions.js');
  const page = new EventEmitter();
  let pauseUiFlipped = false;
  let releaseFirstResponseBody;
  const firstResponseBody = new Promise((resolve) => {
    releaseFirstResponseBody = resolve;
  });
  const createRequest = (title, startedAt) => ({
    method: () => 'POST',
    url: () => 'http://127.0.0.1:4173/playback/session/complete',
    postDataJSON: () => ({ title, started_at: startedAt }),
  });
  const firstRequest = createRequest('Second Fixture Track', '2026-07-23T01:02:02Z');
  const secondRequest = createRequest('Third Fixture Track', '2026-07-23T01:02:03Z');
  const firstResponse = {
    request: () => firstRequest,
    status: () => 200,
    async json() {
      assert.equal(pauseUiFlipped, true);
      await firstResponseBody;
      return { ok: true };
    },
  };
  const secondResponse = {
    request: () => secondRequest,
    status: () => 200,
    async json() {
      assert.equal(
        pauseUiFlipped,
        true,
        'the matching response body must remain observed after the following-track pause boundary',
      );
      return { ok: true };
    },
  };
  const observer = observeLastfmJourneyRequests(page);

  try {
    page.emit('request', firstRequest);
    page.emit('request', secondRequest);
    pauseUiFlipped = true;
    page.emit('response', firstResponse);
    page.emit('requestfinished', firstRequest);
    page.emit('response', secondResponse);
    page.emit('requestfinished', secondRequest);
    await Promise.resolve();
    releaseFirstResponseBody();

    await observer.waitForStableExactJourneys({
      scrobbleTitles: [],
      completionTitles: ['Second Fixture Track', 'Third Fixture Track'],
      timeout: 1000,
    });

    assert.deepEqual(
      observer.completions.map((event) => event.request.title),
      ['Second Fixture Track', 'Third Fixture Track'],
    );
  } finally {
    await observer.stop();
  }

  for (const eventName of ['request', 'response', 'requestfinished', 'requestfailed']) {
    assert.equal(page.listenerCount(eventName), 0, `${eventName} listener must be removed`);
  }
});

test('TrackModalActions waits for the exact production zoom target and settled transform', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const wheelCalls = [];
  let waitCallback = null;
  let waitArg = null;
  const actions = new TrackModalActions({
    lightboxImageSelector: '#image-lightbox-image',
    lightboxImage: {
      async hover() {},
      async evaluate(callback) {
        return callback({ dataset: { lightboxZoom: '1' } });
      },
    },
    page: {
      mouse: {
        async wheel(deltaX, deltaY) {
          wheelCalls.push([deltaX, deltaY]);
        },
      },
    },
    async waitForPageCondition(callback, _options, arg) {
      waitCallback = callback;
      waitArg = arg;
    },
  });

  await actions.zoomCoverLightbox({ steps: 4 });

  assert.deepEqual(wheelCalls, [[0, -120], [0, -120], [0, -120], [0, -120]]);
  assert.deepEqual(waitArg, {
    selector: '#image-lightbox-image',
    finalZoom: 1.8,
  });
  const waitSource = String(waitCallback);
  assert.match(waitSource, /dataset\.lightboxZoom/);
  assert.match(waitSource, /dataset\.lightboxTargetTransform/);
  assert.match(waitSource, /dataset\.lightboxTargetOrigin/);
  assert.match(waitSource, /getAnimations/);
  assert.match(waitSource, /DOMMatrixReadOnly/);
  assert.doesNotMatch(waitSource, /waitForTimeout|setTimeout/);
});


test('detailed cover readiness uses the owning cover image across shared and reused cover wrappers', async () => {
  const { TrackModal } = await import('../e2e/poms/trackModal.js');
  const modal = Object.create(TrackModal.prototype);
  assert.equal(modal.detailedCoverImageSelector, modal.coverImageSelector);
  assert.equal(modal.detailedCoverImageSelector, '#track-modal-cover .track-modal-cover-visual > img');
});


test('cover readiness rejects loaded toolbar icons when the actual artwork is unloaded or collapsed', async () => {
  const vm = require('node:vm');
  const { TrackModal } = await import('../e2e/poms/trackModal.js');
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const modal = Object.create(TrackModal.prototype);
  const { trackModal } = createTrackModalStub({ coverLoaded: true });
  trackModal.detailedCoverImageSelector = modal.detailedCoverImageSelector;
  const calls = [];
  trackModal.waitForPageCondition = async (callback, options, selectors) => calls.push({ callback, selectors });
  await new TrackModalActions(trackModal).waitForLoadedSummary();
  const { callback, selectors } = calls[1];
  class Element {}
  class Image extends Element {
    constructor(complete, naturalWidth, size) { super(); Object.assign(this, { complete, naturalWidth, size }); }
    getBoundingClientRect() { return { width: this.size, height: this.size }; }
  }
  const icons = Array.from({ length: 4 }, () => new Image(true, 24, 24));
  const art = new Image(false, 0, 280);
  const context = {
    HTMLImageElement: Image, HTMLElement: Element,
    document: { querySelector(selector) {
      if (selector === '#track-modal-cover img') return icons[0];
      if (selector === '#track-modal-cover .track-modal-cover-visual > img') return art;
      return null;
    } },
  };
  const predicate = vm.runInNewContext(`(${callback.toString()})`, context);
  assert.equal(predicate(selectors), false, 'decoded toolbar icons cannot satisfy artwork readiness');
  Object.assign(art, { complete: true, naturalWidth: 480, size: 0 });
  assert.equal(predicate(selectors), false, 'decoded but collapsed artwork remains unready');
  art.size = 280;
  assert.equal(predicate(selectors), true, 'the actual decoded visible artwork satisfies readiness');
});

test('TrackModal constructs the shared AlbumTrackTable in the real modal scope', async () => {
  const { TrackModal } = await import('../e2e/poms/trackModal.js');
  const { AlbumTrackTable } = await import('../e2e/poms/components/albumTrackTable.js');
  function locator(description) {
    return {
      description,
      locator: selector => locator(`${description} ${selector}`),
      getByRole: role => locator(`${description} role:${role}`),
      nth: index => locator(`${description} nth:${index}`),
      and: other => locator(`${description} and ${other.description}`),
    };
  }
  const modal = new TrackModal(locator('page'));
  assert.ok(modal.albumTrackTable instanceof AlbumTrackTable);
  assert.equal(modal.albumTrackTable.root.description, 'page #track-modal .album-track-table');
  assert.equal(modal.albumTrackTable.total.description, 'page #track-modal .album-track-table .album-track-table__frame > .album-track-table__total');
  assert.equal(modal.albumTrackTable.summaryLines.description, 'page #track-modal .album-track-table .album-track-table__total :scope > *');
});
