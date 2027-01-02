const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { createHash } = require('node:crypto');
const { EventEmitter } = require('node:events');
const { pathToFileURL } = require('node:url');

const repoRoot = path.join(__dirname, '..', '..');

test('notification history performance data preserves unowned tasks and uses the full count', () => {
  const fixture = read('tests/e2e/helpers/coverLookupNotificationHistoryFixture.js');
  const spec = read('tests/e2e/syntheticLargeLibrary/notificationHistoryPerformance.spec.js');

  assert.match(fixture, /task_key like '\$\{TASK_PREFIX\}%'/u);
  assert.doesNotMatch(fixture, /delete from ops\.cover_lookup_tasks tasks\s+using/u);
  assert.match(
    fixture,
    /select count\(\*\)[\s\S]*?metadata ->> 'source_family' in \('cover_lookup_notifications', 'runtime_cover_lookup_notifications_adapter'\);/u,
  );
  assert.match(fixture, /return existingCount \+ inserted;/u);
  assert.match(spec, /const notificationHistorySize = await seedCoverLookupNotificationHistory\(\);/u);
});

// A wait inside a measurement that ended at the budget's ceiling reported a slow value as a Playwright timeout with
// no number. The wait takes the ordinary deadline; expectTimingBudget judges the measured value.
test('notification history performance waits inside a measurement do not end at the budget ceiling', () => {
  const spec = read('tests/e2e/syntheticLargeLibrary/notificationHistoryPerformance.spec.js');
  const ceilingWaits = spec.split(/\r?\n/u).filter((line) => /_BUDGET\.hardCeiling/u.test(line)).map((line) => line.trim());
  // A budget's ceiling follows the recorded values, so no wait may take its deadline from one, measured or not.
  assert.deepEqual(ceilingWaits, []);
  assert.match(spec, /const MEASURED_WAIT_TIMEOUT_MS = 10_000;/u);
  assert.equal(spec.split('MEASURED_WAIT_TIMEOUT_MS').length - 1, 11);
  for (const budget of ['DRAWER_BUDGET', 'PAGE_BUDGET', 'COVER_LOOKUP_BUDGET', 'GALLERY_SCROLL_BUDGET']) {
    assert.match(spec, new RegExp(`expectTimingBudget\\(expect, [A-Za-z.]+, ${budget}, '[^']+'\\);`, 'u'), `${budget} judges its measured value, by name`);
  }
});

const IDLE_STATUS = {
  scan_in_progress: false,
  covers_in_progress: false,
  pending_cover_refresh_after_scan: false,
  problematic_index_in_progress: false,
};

for (const [title, busy] of [
  ['queued post-scan cover work', { pending_cover_refresh_after_scan: true }],
  // FTC-PATH-VIS-001: Problematic Files lists the scan's albums only once its index has caught up.
  ['the Problematic Files index catching up', { problematic_index_in_progress: true }],
]) test(`scan and cover refresh idle wait includes ${title}`, async () => {
  const { AppBarActions } = await import(pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/appBarActions.js'),
  ).href);
  const statuses = [{ ...IDLE_STATUS, ...busy }, IDLE_STATUS];
  let reads = 0;
  const page = {
    url: () => 'https://album-haven.test/',
    context: () => ({
      cookies: async () => [{
        name: '__Host-album_haven_session',
        value: 'session',
        domain: 'album-haven.test',
        path: '/',
      }],
    }),
    request: {
      async get() {
        const status = statuses[Math.min(reads, statuses.length - 1)];
        reads += 1;
        return { ok: () => true, json: async () => status };
      },
    },
  };

  const result = await new AppBarActions({ page }).waitForScanAndCoverRefreshIdle({
    timeout: 3000,
  });

  assert.equal(reads, 2);
  assert.equal(result, IDLE_STATUS);
});

test('cover cache diagnostics inspect the opaque production key and exact stored epoch', async () => {
  const { GalleryPage } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href);
  const productionUrl = 'http://127.0.0.1:4173/cover?path=album-cover&size=480&v=revision';
  const matchedKeys = [];
  let storedProductionUrl = productionUrl;
  const page = {
    async evaluate(callback, url) {
      const context = {
        URL,
        globalThis: {
          crypto: globalThis.crypto,
          TextEncoder,
          __ALBUM_HAVEN_GALLERY_COVER_CACHE__: {
            activeCount: 48,
            activeProductionUrls: [],
            cacheName: 'gallery-covers',
          },
          caches: {
            async open(name) {
              assert.equal(name, 'gallery-covers');
              return {
                async match(key) {
                  matchedKeys.push(String(key));
                  return {
                    status: 200,
                    headers: {
                      get(header) {
                        if (String(header).toLowerCase() === 'content-type') return 'image/jpeg';
                        if (header === 'X-Album-Haven-Cover-Version') return new URL(storedProductionUrl).searchParams.get('v');
                        return '';
                      },
                    },
                  };
                },
              };
            },
          },
        },
      };
      return require('node:vm').runInNewContext(
        `(${callback.toString()})(url)`,
        { ...context, url },
      );
    },
  };

  const state = await GalleryPage.prototype.readCoverCacheState.call({ page }, productionUrl);

  const opaqueKey = require('node:crypto').createHash('sha256').update('/cover?path=album-cover&size=480').digest('hex');
  assert.deepEqual(matchedKeys, [`http://127.0.0.1:4173/__album-haven-cover/${opaqueKey}`]);
  assert.equal(state.cached, true);
  assert.equal(state.cachedStatus, 200);
  assert.equal(state.cachedType, 'image/jpeg');

  storedProductionUrl = productionUrl.replace('revision', 'stale');
  assert.equal(
    (await GalleryPage.prototype.readCoverCacheState.call({ page }, productionUrl)).cached,
    false,
    'an entry for an older cover revision must not satisfy the diagnostic contract',
  );
});

test('gallery readiness does not confuse absence-blocking membership with applied target proof', async () => {
  const { classifyGalleryAlbumTargetState } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href);
  const snapshot = { canonicalApplied: true, canonicalInventoryComplete: true,
    canonicalMatch: true, attachedMatch: true, canonicalReadyMatch: false };
  assert.deepEqual(classifyGalleryAlbumTargetState(snapshot), {
    status: 'retryable', reason: 'canonical membership awaiting applied evidence',
  });
  assert.equal(classifyGalleryAlbumTargetState({ ...snapshot, canonicalReadyMatch: true }).status, 'ready');
  assert.equal(classifyGalleryAlbumTargetState({ ...snapshot, canonicalMatch: false, attachedMatch: false,
    canonicalInventoryComplete: false }).reason, 'incomplete canonical inventory');
});

test('Artist Tree folding waits for the shell transition to settle', async () => {
  const { NavigationPanelActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/navigationPanelActions.js')).href);
  let reads = 0;
  let clicks = 0;
  const actions = new NavigationPanelActions({
    async readArtistTreeFoldState() {
      reads += 1;
      return { folded: reads > 1, transitioning: reads < 4 };
    },
    artistTreeFoldButton: { async click() { clicks += 1; } },
  });
  const result = await actions.setArtistTreeFolded(true);
  assert.equal(clicks, 1);
  assert.equal(result.transitioning, false);
});

test('sidebar selection actions show the Artists tree before using its links', async () => {
  const { NavigationPanelActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/navigationPanelActions.js')).href);
  const calls = [];
  const indexedArtist = {
    async getAttribute() { calls.push('indexed-read'); return 'Indexed Artist'; },
    async click() { calls.push('indexed-click'); },
  };
  const namedArtist = {
    // Mounted: the action selects it without scrolling the tree to its rank.
    async count() { return 1; },
    async click() { calls.push('named-click'); },
  };
  const actions = new NavigationPanelActions({
    mobileArtistTreeButton: { async isVisible() { return false; } },
    sidebarArtists: { nth() { return indexedArtist; } },
    sidebarArtistByName() { return namedArtist; },
    allArtistsLink: {
      async scrollIntoViewIfNeeded() { calls.push('all-scroll'); },
      async click() { calls.push('all-click'); },
    },
  });
  actions.showArtistsTree = async () => {
    calls.push('unfold');
  };

  await actions.selectSidebarArtistAt(0);
  await actions.selectSidebarArtistByName('Named Artist');
  await actions.clickAllArtists();

  assert.deepEqual(calls, [
    'unfold', 'indexed-read', 'indexed-click',
    'unfold', 'named-click',
    'unfold', 'all-scroll', 'all-click',
  ]);
});

test('showing the Artists tree unfolds a folded panel and switches an unfolded one on its view rail', async () => {
  const { NavigationPanelActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/navigationPanelActions.js')).href);
  const run = async ({ folded, tree, railShown }) => {
    const calls = [];
    const sidebarList = {
      async getAttribute(name) { assert.equal(name, 'data-navigation-tree'); return tree; },
    };
    const actions = new NavigationPanelActions({
      sidebarList,
      async readArtistTreeFoldState() { return { folded, transitioning: false }; },
      // Pointing at the edge brings the hidden view rail back.
      libraryViewsEdge: { async click() { calls.push('edge'); railShown = true; } },
      artistsViewButton: {
        async isVisible() { return railShown; },
        async click() { calls.push('artists'); tree = 'artists'; },
      },
    });
    actions.setArtistTreeFolded = async (value) => { calls.push(`fold:${value}`); tree = 'artists'; };
    // The settled tree is asserted through Playwright; only the user actions are recorded here.
    await actions.showArtistsTree().catch((error) => {
      if (!/toHaveAttribute|toBeVisible|expect|locator/i.test(String(error?.message || error))) throw error;
    });
    return calls;
  };
  assert.deepEqual(await run({ folded: true, tree: 'custom-collections', railShown: false }), ['fold:false']);
  assert.deepEqual(await run({ folded: false, tree: 'custom-collections', railShown: false }), ['edge', 'artists']);
  assert.deepEqual(await run({ folded: false, tree: 'custom-collections', railShown: true }), ['artists']);
  assert.deepEqual(await run({ folded: false, tree: 'artists', railShown: false }), []);
});

test('cover toast entrance observation is cancelled when native search fails', async () => {
  const { CoverLookupActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href);
  const calls = [];
  const action = new CoverLookupActions({
    page: new EventEmitter(),
    observeStartedToastEntrance: async () => ({
      evaluate: async (callback) => callback({ cancel: () => calls.push('cancel') }),
      dispose: async () => calls.push('dispose'),
    }),
  });
  action.startSearch = async () => { throw new Error('Native click failed'); };
  await assert.rejects(action.startSearchAndReadToastPlacement(), /Native click failed/);
  assert.deepEqual(calls, ['cancel', 'dispose']);
});

test('cover toast placement is judged from the worst frame the toast was shown in, after the toast itself is gone', async () => {
  const { CoverLookupActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href);
  const settled = () => ({
    searchRunning: true,
    message: 'Cover search started.',
    toastShown: true,
    progressShown: true,
    visualState: {
      activeAnimationCount: 0, isVisibleClass: true, opacity: '1', transform: 'none',
      rectangle: { x: 400, y: 20, width: 200, height: 40 },
    },
    targetBoxes: {
      modalDialog: { x: 100, y: 10, width: 800, height: 700 },
      modalActions: { x: 100, y: 660, width: 800, height: 50 },
      toolbarRight: { x: 900, y: 0, width: 100, height: 40 },
    },
    stacking: {
      pointerEvents: 'none', toastLayerZIndex: 9000, underlyingCenterElement: 'DIV',
      underlyingOverlayId: 'cover-lookup-modal', underlyingStackingZIndex: 4600, topmostAtCenter: true,
    },
  });
  const place = (change = () => {}) => {
    // The changed frame lies between good ones: neither the first nor the last reading shows it.
    const readings = [settled(), settled(), settled(), settled()];
    change(readings[2]);
    // No toast locator exists here: reading the toast again would throw.
    const action = new CoverLookupActions({
      page: Object.assign(new EventEmitter(), { viewportSize: () => ({ width: 1000, height: 800 }) }),
      observeStartedToastEntrance: async () => ({
        evaluate: async (callback) => callback({
          result: {
            baselineUnsettled: true, busyButtonSeen: true, startedStatusSeen: true, sampledFrames: 4,
            delta: { height: 0, width: 0, x: 0, y: 0 }, readings,
          },
          cancel: () => {},
        }),
        dispose: async () => {},
      }),
    });
    action.startSearch = async () => ({ ok: true });
    return action.startSearchAndReadToastPlacement();
  };
  const placement = await place();
  assert.equal(placement.horizontalCenterDelta, 0);
  assert.deepEqual(placement.overlaps, { modalDialog: true, modalActions: false, toolbarRight: false });
  assert.equal(placement.finalVisualState.transformStable, true);
  assert.equal(placement.underlyingOverlayId, 'cover-lookup-modal');
  assert.equal(placement.topmostAtCenter, true);
  assert.deepEqual(placement.modalGeometryDelta, { height: 0, width: 0, x: 0, y: 0 });
  await assert.rejects(place((frame) => { frame.toastShown = false; }), /settled toast is visible/);
  await assert.rejects(place((frame) => { frame.message = 'Cover search started. Undo'; }), /Cover search started/);
  await assert.rejects(place((frame) => { frame.progressShown = false; }), /search progress is visible/);
  await assert.rejects(place((frame) => { frame.targetBoxes.toolbarRight = null; }), /viewport geometry/);
  await assert.rejects(place((frame) => { frame.stacking = { error: 'Expected the toast layer out of document flow' }; }),
    /out of document flow/);
  // A finished search has no progress, and its dialog may lay its controls out anew.
  await place((frame) => { Object.assign(frame, { searchRunning: false, progressShown: false }); });
  const grown = await place((frame) => { frame.targetBoxes.modalActions = { x: 100, y: 30, width: 800, height: 50 }; });
  assert.deepEqual(grown.overlaps, { modalDialog: true, modalActions: true, toolbarRight: false });
  assert.equal((await place((frame) => { frame.visualState.rectangle.x = 430; })).horizontalCenterDelta, 30);
  assert.equal((await place((frame) => { frame.visualState.rectangle.y = 24; })).finalVisualState.transformStable, false);
  assert.equal((await place((frame) => { frame.visualState.opacity = '0.5'; })).finalVisualState.opacity, '0.5');
  const covered = await place((frame) => {
    Object.assign(frame.stacking, { underlyingStackingZIndex: 9500, underlyingOverlayId: 'other', topmostAtCenter: false });
  });
  assert.equal(covered.topmostAtCenter, false);
  assert.equal(covered.underlyingStackingZIndex, 9500);
  assert.equal(covered.underlyingOverlayId, 'other');
  assert.equal((await place((frame) => { frame.stacking.pointerEvents = 'auto'; })).pointerEvents, 'auto');
});

test('notification hover evidence waits for finite owned transitions before reading styles', async () => {
  const { CoverLookup } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/coverLookup.js')).href);
  let finishTransition;
  let styleReads = 0;
  const finished = new Promise((resolve) => { finishTransition = resolve; });
  const element = { getAnimations: () => [
    { effect: { getComputedTiming: () => ({ endTime: 150 }) }, finished },
    {
      effect: { getComputedTiming: () => ({ endTime: Infinity }) },
      get finished() { throw new Error('Must not await an infinite decorative animation'); },
    },
  ] };
  const reading = CoverLookup.prototype.readTaskClearHoverStyle.call({
    taskClearButtonByTitle: () => ({
      evaluate: (callback) => require('node:vm').runInNewContext(`(${callback})`, {
        getComputedStyle: () => { styleReads += 1; return { outline: 'solid', backgroundColor: 'red', cursor: 'pointer' }; },
      })(element),
    }),
  }, 'Test album');
  assert.equal(styleReads, 0);
  finishTransition();
  assert.deepEqual(JSON.parse(JSON.stringify(await reading)), { outline: 'solid', background: 'red', cursor: 'pointer' });
  assert.equal(styleReads, 1);
});

test('cover toast entrance observer detects movement and owns bounded cleanup', async (t) => {
  const { CoverLookup } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/coverLookup.js')).href);
  const vm = require('node:vm');
  for (const scenario of ['stable', 'translation', 'resize', 'settled-after-baseline', 'settled-first-running-frame', 'already-settled', 'already-animating', 'moves-after-settling', 'grows-after-answer', 'search-ends', 'progress-returns', 'leaves-early', 'timeout', 'cancel']) {
    await t.test(scenario, async () => {
      const frames = new Map();
      const timers = new Map();
      let nextId = 0;
      let settled = scenario === 'already-settled';
      let progressVisible = false;
      let toastVisible = ['already-settled', 'already-animating'].includes(scenario);
      let rectangle = { x: 100, y: 50, width: 800, height: 700 };
      let toastRectangle = { x: 400, y: 20, left: 400, top: 20, width: 200, height: 40 };
      class HTMLElement {}
      const toastLayer = Object.assign(new HTMLElement(), { style: { position: 'fixed', pointerEvents: 'none', zIndex: '9000' } });
      const overlay = Object.assign(new HTMLElement(), { id: 'cover-lookup-modal', style: { zIndex: '4600' } });
      const underlying = Object.assign(new HTMLElement(), {
        tagName: 'DIV', parentElement: overlay, style: { zIndex: 'auto' }, closest: () => overlay,
      });
      const toast = {
        querySelector: () => ({ textContent: 'Cover search started.' }),
        get isConnected() { return toastVisible; },
        closest: () => toastLayer,
        getClientRects: () => [toastRectangle],
        getBoundingClientRect: () => ({ ...toastRectangle }),
        classList: { contains: () => settled },
        getAnimations: () => settled ? [] : [{ playState: 'running' }],
      };
      const modal = {
        querySelector: () => ({
          getClientRects: () => [{}],
          getBoundingClientRect: () => ({ x: 120, y: 300, width: 600, height: progressVisible ? 80 : 0 }),
        }),
        getClientRects: () => [rectangle],
        getBoundingClientRect: () => ({ ...rectangle }),
      };
      const HTMLButtonElement = class {};
      const findBetterButton = new HTMLButtonElement();
      findBetterButton.disabled = true;
      const modalStatus = { textContent: 'Cover search started.' };
      const context = {
        HTMLButtonElement,
        HTMLElement,
        document: {
          elementFromPoint: (x, y) => (x === 500 && y === 40 ? underlying : null),
          querySelector: (selector) => {
            if (selector === '.absent') return null;
            if (selector === '.find-better') return findBetterButton;
            if (selector === '.modal-status') return modalStatus;
            return modal;
          },
          querySelectorAll: () => toastVisible ? [toast] : [],
        },
        getComputedStyle: (element) => element?.style
          || ({ opacity: settled ? '1' : '0.5', transform: 'none', visibility: 'visible' }),
        requestAnimationFrame: (callback) => { frames.set(++nextId, callback); return nextId; },
        cancelAnimationFrame: (id) => frames.delete(id),
        setTimeout: (callback) => { timers.set(++nextId, callback); return nextId; },
        clearTimeout: (id) => timers.delete(id),
      };
      const measurement = await CoverLookup.prototype.observeStartedToastEntrance.call({
        findBetterButtonSelector: '.find-better',
        modalDialogSelector: '.dialog',
        modalStatusSelector: '.modal-status',
        toastOcclusionTargetSelectors: { modalDialog: '.dialog', toolbarRight: '.absent' },
        toastSelector: '.toast',
        page: { evaluateHandle: (callback, args) => vm.runInNewContext(`(${callback})`, context)(args) },
      }, { timeout: 100 });
      const paint = () => {
        const [id, callback] = frames.entries().next().value;
        frames.delete(id);
        callback();
      };
      paint();
      if (scenario.startsWith('already-')) {
        assert.equal(frames.size, 0, 'a pre-existing matching toast must reject observation');
      } else {
        assert.equal(frames.size, 1, 'the pre-search observer must remain armed');
      }
      if (scenario === 'timeout') {
        [...timers.values()][0]();
      } else if (scenario === 'cancel') {
        measurement.cancel();
      } else if (scenario.startsWith('already-')) {
        // The observer rejected the stale toast before the new search action.
      } else {
        progressVisible = true;
        if (scenario === 'settled-first-running-frame') {
          toastVisible = true;
          settled = true;
        } else if (scenario !== 'settled-after-baseline') {
          toastVisible = true;
        }
        paint();
        if (scenario === 'settled-first-running-frame') {
          if (frames.size) paint();
          if (frames.size) paint();
        } else if (scenario === 'settled-after-baseline') {
          toastVisible = true;
          settled = true;
          paint();
          paint();
          paint();
        } else if (scenario !== 'already-settled') {
          if (scenario === 'translation') rectangle = { ...rectangle, x: 104, y: 48 };
          if (scenario === 'resize') rectangle = { ...rectangle, height: 710, width: 802 };
          paint();
          // A transient movement must remain detectable after the rectangle recovers.
          rectangle = { x: 100, y: 50, width: 800, height: 700 };
          settled = true;
          paint();
          paint();
          if (scenario === 'leaves-early') toastVisible = false;
          if (scenario === 'moves-after-settling') toastRectangle = { ...toastRectangle, y: 24 };
          paint();
          if (scenario === 'grows-after-answer') {
            // The dialog redraws under the settled toast, then takes its size back.
            rectangle = { ...rectangle, y: 30, height: 740 };
            paint();
            rectangle = { x: 100, y: 50, width: 800, height: 700 };
            paint();
          }
          if (['search-ends', 'progress-returns'].includes(scenario)) {
            progressVisible = false;
            rectangle = { ...rectangle, height: 500 };
            paint();
          }
          if (scenario === 'progress-returns') {
            progressVisible = true;
            paint();
          }
        }
        if (frames.size) {
          // The toast starts to leave: its last frames are not judged, and nothing reads it afterwards.
          settled = false;
          paint();
          assert.equal(frames.size, 0, 'the measurement ends when the toast leaves');
        }
        toastVisible = false;
      }
      const result = await measurement.result;
      if (scenario.startsWith('already-')) assert.match(result.error, /already present/);
      else if (scenario === 'timeout') assert.match(result.error, /Timed out/);
      else if (scenario === 'cancel') assert.match(result.error, /cancelled/);
      else if (['progress-returns', 'leaves-early'].includes(scenario)) assert.match(result.error, /disappeared/);
      else {
        assert.equal(result.baselineUnsettled, true);
        const settledFrames = { 'grows-after-answer': 5, 'search-ends': 4 }[scenario] || 3;
        assert.equal(result.sampledFrames,
          settledFrames + (['settled-after-baseline', 'settled-first-running-frame'].includes(scenario) ? 0 : 2));
        const readings = JSON.parse(JSON.stringify(result.readings));
        assert.equal(readings.length, settledFrames, 'one reading for every frame the toast is shown settled');
        assert.deepEqual(readings[0], {
          message: 'Cover search started.',
          toastShown: true,
          searchRunning: true,
          progressShown: true,
          visualState: {
            activeAnimationCount: 0,
            isVisibleClass: true,
            opacity: '1',
            rectangle: { x: 400, y: 20, width: 200, height: 40 },
            transform: 'none',
          },
          targetBoxes: { modalDialog: { x: 100, y: 50, width: 800, height: 700 }, toolbarRight: null },
          stacking: {
            pointerEvents: 'none', toastLayerZIndex: 9000, underlyingCenterElement: 'DIV',
            underlyingOverlayId: 'cover-lookup-modal', underlyingStackingZIndex: 4600, topmostAtCenter: true,
          },
        });
        assert.deepEqual(readings.map((frame) => frame.visualState.rectangle.y),
          scenario === 'moves-after-settling' ? [20, 20, 24] : Array(settledFrames).fill(20));
        assert.deepEqual(readings.map((frame) => frame.targetBoxes.modalDialog.height), {
          'grows-after-answer': [700, 700, 700, 740, 700], 'search-ends': [700, 700, 700, 500],
        }[scenario] || [700, 700, 700]);
        assert.deepEqual(readings.map((frame) => frame.searchRunning),
          scenario === 'search-ends' ? [true, true, true, false] : Array(settledFrames).fill(true));
        assert.deepEqual(JSON.parse(JSON.stringify(result.delta)), {
          height: { resize: 10, 'grows-after-answer': 40 }[scenario] || 0,
          width: scenario === 'resize' ? 2 : 0,
          x: scenario === 'translation' ? 4 : 0,
          y: { translation: 2, 'grows-after-answer': 20 }[scenario] || 0,
        });
      }
      assert.equal(frames.size, 0);
      assert.equal(timers.size, 0);
      measurement.cancel();
      assert.equal(frames.size, 0, 'cleanup remains safe after completion');
    });
  }
});

function read(relativePath) {
  return fs.readFileSync(path.join(repoRoot, relativePath), 'utf8').replace(/\r\n?/gu, '\n');
}

test('warning regression clears search before navigating to visible All artists root', () => {
  const source = read('tests/e2e/specs/galleryInteractionRegressions.spec.js');
  const clear = source.indexOf("await searchToolbarActions.clearSearch({ submitWithEnter: true });");
  const visible = source.indexOf('await expect(ui.rootSidebar).toBeVisible();', clear);
  const navigate = source.indexOf('await ui.rootSidebar.click();', visible);
  assert.ok(clear >= 0, 'scenario must clear the narrowing search');
  assert.ok(visible > clear, 'scenario must prove the All artists root is actionable after clearing search');
  assert.ok(navigate > visible, 'scenario must navigate through All artists to activate the deferred warning');
});

test('FTC-COVERS-016 keeps the 7500px local cover active when matching remote art is not an improvement', () => {
  const spec = read('tests/e2e/specs/coverLookupMatching.spec.js');
  const allowedResolutionSet = spec.match(
    /const ALLOWED_MATCH_RESOLUTIONS = new Set\(\[([\s\S]*?)\]\);/u,
  );

  assert.ok(allowedResolutionSet, 'FTC-COVERS-016 must keep an explicit allowed-resolution set.');
  assert.match(allowedResolutionSet[1], /'2937x6819'/u);
  assert.match(allowedResolutionSet[1], /'4518x4518'/u);
  assert.match(spec, /const FALSE_MATCH_NAMES = \[[\s\S]*?\];/u);
  assert.match(spec, /const FALSE_MATCH_RESOLUTIONS = new Set\(\[[\s\S]*?\]\);/u);
  assert.match(spec, /const FALSE_ARTIST_IDENTITIES = \[[\s\S]*?\];/u);
  assert.match(
    spec,
    /expect\(candidates\.some\(\(candidate\) => FALSE_MATCH_NAMES\.includes\(candidate\.name\)\)\)\.toBe\(false\)/u,
  );
  assert.match(
    spec,
    /expect\(candidates\.some\(\(candidate\) => FALSE_MATCH_RESOLUTIONS\.has\(candidate\.resolution\)\)\)[\s\S]*?\.toBe\(false\)/u,
  );
  assert.match(
    spec,
    /baselineLocalCover = await coverLookupActions\.readActiveLocalCoverEvidence\(\);[\s\S]*?expect\(baselineLocalCover\.isActive\)\.toBe\(true\);[\s\S]*?expect\(baselineLocalCover\.image\.naturalWidth\)\.toBe\(480\);[\s\S]*?expect\(baselineLocalCover\.resolution\)\.toBe\('7500x7500'\);/u,
  );
  assert.match(
    spec,
    /baselineFullSizeCover = await coverLookupActions\.readFullSizeCoverEvidence\(\{[\s\S]*?source: baselineLocalCover\.fullSizeSource,[\s\S]*?\}\);/u,
  );
  assert.match(
    spec,
    /expect\(providerEvidence\.fixture_original_source_sha256\)\.toBe\(\s*baselineFullSizeCover\.sha256\.toLowerCase\(\),?\s*\);/u,
  );
  assert.match(
    spec,
    /expect\(providerEvidence\.fixture_candidate_artists\)[\s\S]*?\.toEqual\(expect\.arrayContaining\(FALSE_ARTIST_IDENTITIES\)\);/u,
  );
  assert.match(
    spec,
    /const selectedCandidates = candidates\.filter\(\(candidate\) => candidate\.selected\);\s*expect\(selectedCandidates\)\.toHaveLength\(0\);/u,
  );
  assert.match(
    spec,
    /preservedLocalCover = await coverLookupActions\.readActiveLocalCoverEvidence\(\);[\s\S]*?expect\(preservedLocalCover\.isActive\)\.toBe\(true\);[\s\S]*?expect\(preservedLocalCover\.sourcePath\)\.toBe\(baselineLocalCover\.sourcePath\);[\s\S]*?expect\(preservedLocalCover\.image\.naturalWidth\)\.toBe\(480\);[\s\S]*?expect\(preservedLocalCover\.resolution\)\.toBe\('7500x7500'\);/u,
  );
  assert.match(
    spec,
    /preservedFullSizeCover = await coverLookupActions\.readFullSizeCoverEvidence\(\{[\s\S]*?source: preservedLocalCover\.fullSizeSource,[\s\S]*?\}\);[\s\S]*?expect\(preservedFullSizeCover\.sha256\)\.toBe\(baselineFullSizeCover\.sha256\);/u,
  );
  assert.match(spec, /expect\(thirdPartyRequestEvidence\.snapshot\(\)\)\.toEqual\(\[\]\);/u);
});

test('cover lookup local-card resolution locators stay owned by the CoverLookup POM', () => {
  const pom = read('tests/e2e/poms/coverLookup.js');
  const actions = read('tests/e2e/actions/coverLookupActions.js');

  assert.match(
    pom,
    /localCoverResolutionWithin\(card\)\s*\{[\s\S]*?card\.locator\(this\.localCoverResolutionWithinCardSelector\)\.first\(\);?[\s\S]*?\}/u,
    'CoverLookup must expose the local-cover resolution locator through its POM API.',
  );
  assert.doesNotMatch(
    actions,
    /\.locator\s*\(/u,
    'CoverLookupActions must consume POM-owned locators instead of constructing locators.',
  );
  assert.match(
    actions,
    /this\.coverLookup\.localCoverResolutionWithin\(card\)\.textContent\(\)/u,
    'Local-cover evidence must read its resolution through the CoverLookup POM.',
  );
});

test('core E2E actions use real Playwright input without DOM event fallbacks', () => {
  const appBar = read('tests/e2e/actions/appBarActions.js');
  const navigation = read('tests/e2e/actions/navigationPanelActions.js');
  const player = read('tests/e2e/actions/globalPlayerActions.js');
  const loops = read('tests/e2e/actions/utilityLoopsActions.js');

  for (const source of [appBar, navigation, player, loops]) {
    assert.doesNotMatch(source, /\.dispatchEvent\s*\(/);
    assert.doesNotMatch(source, /\.evaluate\s*\(/);
  }
  assert.match(appBar, /scanIndicator\.click\(\{ button: 'right' \}\)/);
  assert.doesNotMatch(navigation, /\.click\(\{[\s\S]*?force\s*:/);
  assert.match(navigation, /clickAllArtists does not accept forced clicks/);
  assert.match(player, /loopStartHandle\.focus\(\)[\s\S]*keyboard\.press\('Escape'\)/);
  assert.match(player, /page\.mouse\.down\(\)[\s\S]*page\.mouse\.move\([\s\S]*page\.mouse\.up\(\)/);
  assert.doesNotMatch(loops, /catch\s*\([^)]*\)\s*\{[\s\S]*data-loop-play/);
});

test('tag-save permission fault injection is isolated, allowlisted, and idempotently restored', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/postgresPrivilegeHelpers.js'),
  ).href;
  const { temporarilyRevokeRuntimeDeletePrivileges } = await import(moduleUrl);
  const validEnv = {
    ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL:
      'postgresql://album_haven_migrator_f_123_1_2@localhost:54329/album_haven_ci_f_123_1_2',
  };
  let rejectedExecCount = 0;
  const rejectedExec = async () => {
    rejectedExecCount += 1;
    return { stdout: '' };
  };

  await assert.rejects(
    temporarilyRevokeRuntimeDeletePrivileges(
      ['library.ignored_versions'],
      {
        env: {
          ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL:
            'postgresql://album_haven_migrator@localhost:54329/album_haven_core',
        },
        execFileAsync: rejectedExec,
        platform: 'win32',
      },
    ),
    /requires album_haven_fake_e2e/u,
  );
  await assert.rejects(
    temporarilyRevokeRuntimeDeletePrivileges(
      ['library.local_albums'],
      {
        env: validEnv,
        execFileAsync: rejectedExec,
        platform: 'win32',
      },
    ),
    /rejects library\.local_albums/u,
  );
  assert.equal(rejectedExecCount, 0);

  const calls = [];
  const execFileAsync = async (command, args, options) => {
    calls.push({ args, command, options });
    if (calls.length === 1) {
      return {
        stdout: [
          'library.ignored_versions|t',
          'library.manual_versions|true',
          '',
        ].join('\n'),
      };
    }
    return { stdout: '' };
  };
  const guard = await temporarilyRevokeRuntimeDeletePrivileges(
    ['library.manual_versions', 'library.ignored_versions'],
    { env: validEnv, execFileAsync, platform: 'win32' },
  );
  await guard.restore();
  await guard.restore();

  assert.equal(calls.length, 3);
  assert.ok(calls.every((call) => call.options.windowsHide === true));
  assert.ok(calls.every((call) => (
    call.args.includes('--set=ON_ERROR_STOP=1')
    && call.args.some((arg) => arg.includes('album_haven_ci_f_123_1_2'))
  )));
  assert.match(calls[0].args.at(-1), /has_table_privilege\('album_haven_app_f_123_1_2'/u);
  assert.match(calls[1].args.at(-1), /^--command=revoke delete on table library\.ignored_versions, library\.manual_versions from album_haven_app_f_123_1_2$/u);
  assert.match(calls[2].args.at(-1), /^--command=grant delete on table library\.ignored_versions, library\.manual_versions to album_haven_app_f_123_1_2$/u);

  let prebrokenCalls = 0;
  await assert.rejects(
    temporarilyRevokeRuntimeDeletePrivileges(
      ['library.ignored_versions', 'library.manual_versions'],
      {
        env: validEnv,
        execFileAsync: async () => {
          prebrokenCalls += 1;
          return {
            stdout: [
              'library.ignored_versions|t',
              'library.manual_versions|f',
              '',
            ].join('\n'),
          };
        },
        platform: 'win32',
      },
    ),
    /missing library\.manual_versions/u,
  );
  assert.equal(prebrokenCalls, 1);
});

test('FTC-TAGS-023 keeps SQL in a helper and browser behavior in actions', () => {
  const helper = read('tests/e2e/helpers/postgresPrivilegeHelpers.js');
  const connectionGuard = read('tests/e2e/helpers/isolatedPostgresConnection.js');
  const tagEditorActions = read('tests/e2e/actions/tagEditorActions.js');
  const trackModalActions = read('tests/e2e/actions/trackModalActions.js');
  const spec = read('tests/e2e/specs/nonAlbumRarity.spec.js');

  assert.match(helper, /ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL/);
  assert.match(helper, /resolveIsolatedE2ESetupConnection/);
  assert.match(connectionGuard, /album_haven_fake_e2e/);
  assert.match(connectionGuard, /album_haven_ci_<suffix>\/album_haven_migrator_<suffix>/);
  assert.match(helper, /library\.ignored_versions/);
  assert.match(helper, /library\.manual_versions/);
  assert.doesNotMatch(spec, /\b(?:execFile|psql|revoke delete|grant delete)\b/iu);
  assert.match(
    tagEditorActions,
    /applyAndWaitForAsyncFailure[\s\S]*save_task_id[\s\S]*toBe\('failed'\)[\s\S]*repairAlertMessage\)\.toContainText\([\s\S]*failedTaskError[\s\S]*editPayload:\s*payload/,
  );
  assert.match(
    trackModalActions,
    /readAlbumIdentity[\s\S]*editTagsButton\.getAttribute\('data-album-key'\)/,
  );
  assert.match(
    spec,
    // Owner-approved (2026-11-29): the case fails at its file write, as FTC-TAGS-008.
    /FTC-TAGS-023[\s\S]*temporarilyMakeGeneratedMp3Unwritable[\s\S]*applyAndWaitForFailure[\s\S]*unwritableTrack\.restore\(\)[\s\S]*failure_stage\)\.toBe\('media_write'\)[\s\S]*applyAndWaitForSavedFiles/,
  );
});

test('FTC-NON-ALBUM-006 keeps one canonical rarity album before and after reload', () => {
  const spec = read('tests/e2e/specs/nonAlbumRarity.spec.js');
  const scenarioStart = spec.indexOf(
    "test('FTC-NON-ALBUM-010 / FTC-NON-ALBUM-009 / FTC-NON-ALBUM-008 / FTC-NON-ALBUM-007 / FTC-NON-ALBUM-006 / FTC-TAGS-007 / FTC-NON-ALBUM-005 keeps rarity modal transitions and sibling album state canonical'",
  );
  const scenarioEnd = spec.indexOf('\ntest(', scenarioStart + 1);
  assert.ok(scenarioStart >= 0, 'Expected the combined rarity scenario.');
  const scenario = spec.slice(
    scenarioStart,
    scenarioEnd >= 0 ? scenarioEnd : spec.length,
  );
  const albumReadCall = 'const albumNames = await galleryActions.readAlbumNamesByHeading(RARITY_ARTIST);';
  const albumReadPositions = [...scenario.matchAll(
    /const albumNames = await galleryActions\.readAlbumNamesByHeading\(RARITY_ARTIST\);/gu,
  )].map((match) => match.index);

  assert.match(scenario, /async \(\{[\s\S]*navigationPanelActions,[\s\S]*\}\) =>/u);
  assert.equal(albumReadPositions.length, 2, 'Expected canonical-card checks before and after reload.');
  assert.match(
    scenario.slice(0, albumReadPositions[0]),
    /trackModalActions\.close\(\);[\s\S]*searchToolbarActions\.clearSearch\(\{ submitWithEnter: true \}\);[\s\S]*searchToolbarActions\.waitForQuery\(''\);[\s\S]*galleryActions\.waitForGalleryReady\(\);[\s\S]*navigationPanelActions\.selectSidebarArtistByName\(RARITY_ARTIST\);[\s\S]*navigationPanelActions\.waitForSidebarSelection\(RARITY_ARTIST\);\s*$/u,
  );
  assert.match(
    scenario.slice(albumReadPositions[0] + albumReadCall.length, albumReadPositions[1]),
    /expect\(albumNames\.filter\(\(albumName\) => albumName === RARITY_ALBUM\)\)\.toEqual\(\[RARITY_ALBUM\]\);[\s\S]*expect\(new Set\(albumNames\)\.size\)\.toBe\(albumNames\.length\);[\s\S]*searchToolbarActions\.reloadCurrentView\(\);[\s\S]*galleryActions\.waitForGalleryReady\(\);[\s\S]*searchToolbarActions\.waitForQuery\(''\);[\s\S]*navigationPanelActions\.waitForSidebarSelection\(RARITY_ARTIST\);[\s\S]*galleryActions\.waitForAlbumVisibleUnderHeading\(RARITY_ARTIST, RARITY_ALBUM\);\s*$/u,
  );
  assert.match(
    scenario.slice(albumReadPositions[1] + albumReadCall.length),
    /expect\(albumNames\.filter\(\(albumName\) => albumName === RARITY_ALBUM\)\)\.toEqual\(\[RARITY_ALBUM\]\);[\s\S]*expect\(new Set\(albumNames\)\.size\)\.toBe\(albumNames\.length\);/u,
  );
});

test('search-clear observation latches family visibility only from an atomic active-request sample', () => {
  const searchToolbar = read('tests/e2e/poms/searchToolbar.js');

  assert.match(
    searchToolbar,
    /artistFamilyPanelVisible:\s*visible\(artistFamilyPanel\),[\s\S]*?runtimeViewRequestActive:/,
  );
  assert.match(
    searchToolbar,
    /familyControlsVisibleDuringActiveRequest\s*\|\|=\s*Boolean\(\s*domResult\.artistFamilyPanelVisible\s*&&\s*domResult\.runtimeViewRequestActive\s*\)/,
  );
  assert.doesNotMatch(
    searchToolbar,
    /familyControlsVisibleDuringActiveRequest\s*\|\|=\s*Boolean\(\s*activeViewDataRequests\.size\s*>\s*0/,
  );
  assert.match(
    searchToolbar,
    /familyControlsVisibleDuringActiveRequest:\s*finalTransitionObservation\.familyControlsVisibleDuringActiveRequest/,
  );
});

test('active sidebar viewport evidence uses the scrolling sidebar and excludes the player overlap', () => {
  const navigation = read('tests/e2e/actions/navigationPanelActions.js');

  assert.match(
    navigation,
    /document\.querySelector\(selectors\.sidebarScrollContainerSelector\)/,
  );
  assert.match(
    navigation,
    /document\.querySelector\(selectors\.globalPlayerSelector\)/,
  );
  // The tree list scrolls: unscrolled, its first row may sit on the list's top edge; scrolled, rows clear it.
  assert.match(navigation, /const topPadding = sidebar\.scrollTop > 0 \? selectors\.viewportPadding : 0;/);
  assert.match(navigation, /activeRect\.top >= sidebarRect\.top \+ topPadding/);
  assert.match(
    navigation,
    /const visibleBottom = Math\.min\([\s\S]*sidebarRect\.bottom - selectors\.viewportPadding,[\s\S]*playerRect\.top - selectors\.viewportPadding[\s\S]*activeRect\.bottom <= visibleBottom/,
  );
  assert.doesNotMatch(navigation, /sidebarList\.getBoundingClientRect\(\)/);
});

test('offscreen sidebar setup scrolls the opposite boundary based on the target position', () => {
  const navigation = read('tests/e2e/actions/navigationPanelActions.js');

  assert.match(navigation, /const firstArtist = this\.navigationPanel\.sidebarArtists\.first\(\)/);
  assert.match(navigation, /const lastArtist = this\.navigationPanel\.sidebarArtists\.last\(\)/);
  assert.match(navigation, /const artistCount = await this\.navigationPanel\.sidebarArtists\.count\(\)/);
  assert.match(navigation, /let targetIndex = -1/);
  assert.match(
    navigation,
    /sidebarArtists\.nth\(index\)\.getAttribute\('data-sidebar-artist'\)/,
  );
  assert.match(
    navigation,
    /targetIndex >= artistCount \/ 2[\s\S]*\? firstArtist[\s\S]*: lastArtist/,
  );
  assert.match(navigation, /await boundaryArtist\.scrollIntoViewIfNeeded\(\)/);
  assert.match(navigation, /timeout: options\.timeout \|\| 10000/);
});

test('search correctness E2E covers identical-query reselection and explicit no-match clearing', () => {
  const actions = read('tests/e2e/actions/searchToolbarActions.js');
  const spec = read('tests/e2e/specs/searchTreeCorrectness.spec.js');
  const naturalClearStart = actions.indexOf('async clearSearchWithEnter(options = {})');
  const naturalClearEnd = actions.indexOf('\n  async ', naturalClearStart + 1);
  assert.ok(naturalClearStart >= 0, 'Expected an explicitly submitted search-clear action.');
  const naturalClear = actions.slice(
    naturalClearStart,
    naturalClearEnd >= 0 ? naturalClearEnd : actions.length,
  );

  assert.match(naturalClear, /input\.fill\(''\)/);
  assert.match(naturalClear, /recentSearchPopover\)\.toBeHidden/);
  assert.match(naturalClear, /waitForQuery\('', options\)/);
  assert.match(naturalClear, /\.press\('Enter'\)/);
  assert.doesNotMatch(naturalClear, /applyButton\.click\(\)/);
  assert.match(
    spec,
    /search\(ONE_FAMILY_QUERY, \{ submitWithEnter: true \}\)[\s\S]*waitForSidebarSelection\(ONE_FAMILY_QUERY\)/,
  );
  assert.match(
    spec,
    /search\(ONE_FAMILY_QUERY, \{ clickApply: true \}\)[\s\S]*waitForSidebarSelection\(ONE_FAMILY_QUERY\)/,
  );
  assert.match(
    spec,
    /openRecentSearches\(\)[\s\S]*clearSearchWithEnter\(\)[\s\S]*waitForGalleryReady\(\)[\s\S]*waitForGalleryScrollAtStart\(\)/,
  );
});

test('scan-cold retries a swallowed status-menu click before selecting the already-open menu action', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/appBarActions.js')).href;
  const { AppBarActions } = await import(moduleUrl);
  const interactions = [];
  let statusMenuVisible = false;
  const actions = new AppBarActions({
    scanIndicator: {
      async click(options) {
        interactions.push(options?.button === 'right' ? 'open-menu' : 'scan-indicator');
        if (interactions.filter((interaction) => interaction === 'open-menu').length >= 2) {
          statusMenuVisible = true;
        }
      },
    },
    scanActionButton: {
      async click() {
        interactions.push('select-action');
      },
    },
    statusContextMenu: {
      async isVisible() {
        return statusMenuVisible;
      },
    },
  });

  await actions.openStatusMenu();
  await actions.goToScanPage({ menuAlreadyOpen: true });

  assert.deepEqual(interactions, ['open-menu', 'open-menu', 'select-action']);
  assert.match(
    read('tests/e2e/scanPerformance/scanPerformance.spec.js'),
    /openStatusMenu\(\)[\s\S]{0,240}goToScanPage\(\{ menuAlreadyOpen: true \}\)/,
  );
});

test('FTC-OPS-003E requires local-image cover authority and keeps cancellation off the Scan Page', () => {
  const spec = read('tests/e2e/scanPerformance/scanPerformance.spec.js');
  const scenarioStart = spec.indexOf('test(`${SCAN_CANCEL_CASE_ID}');
  assert.ok(scenarioStart >= 0, 'Expected the FTC-OPS-003E Scan Page cancellation scenario.');
  const scenario = spec.slice(scenarioStart);

  assert.match(
    scenario,
    /waitForVisibleGalleryCoversLoaded\(\{\s*minimumCount:\s*6,\s*requireLocalImage:\s*true,\s*timeout:\s*60000,\s*\}\);/,
  );
  assert.match(
    scenario,
    /triggerIncrementalScanAndWaitForBusy\(\);\s*await scanPageActions\.expectCancelAbsent\(\);\s*await appBarActions\.openStatusMenu\(\);/,
  );
  assert.match(
    scenario,
    /triggerFullRescanAndWaitForBusy\(\);\s*await scanPageActions\.expectCancelAbsent\(\);\s*await appBarActions\.openStatusMenu\(\);/,
  );
  assert.match(
    read('music_app/static/js/runtime/status-ui-helpers.js'),
    /covers_in_progress[\s\S]*coverBusy[\s\S]*syncStatusContextButtonPresentation\(fetchOrCancelButton, \{[\s\S]*action: 'cancel-cover-scan'[\s\S]*label: 'Cancel Album Cover Scan'/,
  );
});

test('stable search clearing establishes user focus before observing network activity', () => {
  const actions = read('tests/e2e/actions/searchToolbarActions.js');
  const methodStart = actions.indexOf('async clearSearchAndObserveStableGallery(options = {})');
  const methodEnd = actions.indexOf('\n  async ', methodStart + 1);
  assert.ok(methodStart >= 0, 'Expected the stable search-clear action.');
  const method = actions.slice(methodStart, methodEnd >= 0 ? methodEnd : actions.length);

  assert.match(method, /input\.focus\(\)/);
  assert.ok(
    method.indexOf('input.focus()') < method.indexOf('startSearchClearTransitionObservation()'),
    'User focus must cancel pending gallery reconciliation before request observation starts.',
  );
});

test('Scan Page phase observation reads current titles without nested subprogress or hidden future labels', async () => {
  const vm = require('node:vm');
  const { ScanPage } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/scanPage.js')).href);
  const { ScanPageActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/scanPageActions.js')).href);
  class Element {
    constructor(textContent = '') { this.textContent = textContent; this.hidden = false; }
    getBoundingClientRect() { return { width: this.hidden ? 0 : 100, height: this.hidden ? 0 : 30 }; }
    querySelector(selector) { return selector === 'strong' ? this.title || null : null; }
  }
  const loader = new Element();
  const title = new Element('Scanning the library');
  const cancel = new Element();
  const browse = new Element();
  const stageTitles = ['Discover files', 'Read tags & metadata', 'Update cover art', 'Refresh artist relations'];
  const stages = stageTitles.map((label) => {
    const stage = new Element(`${label}elapsed 1s · 180 of 1001 albums`);
    stage.title = new Element(label);
    return stage;
  });
  let currentStage = stages[0];
  let inspect;
  let disconnected = false;
  const scanPage = Object.create(ScanPage.prototype);
  scanPage.page = {
    async evaluateHandle(callback, selectors) {
      const observation = vm.runInNewContext(`(${callback.toString()})(selectors)`, {
        selectors, HTMLElement: Element,
        getComputedStyle: () => ({ display: 'block', visibility: 'visible' }),
        document: {
          documentElement: {},
          querySelector: (selector) => ({
            [scanPage.loaderSelector]: loader, [scanPage.titleSelector]: title,
            [scanPage.cancelButtonSelector]: cancel, [scanPage.browseButtonSelector]: browse,
          }[selector] || null),
          querySelectorAll: (selector) => selector === '#library-loader-phase-guide [data-scan-stage].is-current'
            ? [currentStage] : [],
        },
        MutationObserver: class {
          constructor(callback) { inspect = callback; }
          observe() {}
          disconnect() { disconnected = true; }
        },
      });
      return { evaluate: async (read) => read(observation), dispose: async () => {} };
    },
  };
  const observation = await scanPage.startPhaseObservation();
  for (const stage of stages.slice(1)) { currentStage = stage; inspect(); }
  title.textContent = 'Your local library is ready.';
  currentStage = new Element('Hidden future phase');
  currentStage.title = new Element('Hidden future phase');
  currentStage.hidden = true;
  inspect();
  const result = await observation.finish();
  assert.ok(disconnected);
  for (const label of stageTitles) assert.ok(result.titles.includes(label), `Missing active phase: ${label}`);
  assert.ok(result.titles.every((label) => !label.includes('180 of 1001 albums')));
  assert.ok(!result.titles.includes('Hidden future phase'));
  assert.deepEqual(Object.keys(result).sort(), ['titles']);
  const actions = new ScanPageActions(scanPage);
  actions.expectPhaseObservation(result);
  // Owner (2026-12-04): artist relations move to the MusicBrainz work, so a scan without a relations
  // phase is complete; every other phase stays required.
  actions.expectPhaseObservation({ titles: result.titles.filter((label) => label !== 'Refresh artist relations') });
  for (const required of ['Discover files', 'Read tags & metadata', 'Update cover art', 'Your local library is ready.']) {
    assert.throws(() => actions.expectPhaseObservation({ titles: result.titles.filter((label) => label !== required) }),
      undefined, `Missing ${required} must fail`);
  }
});

test('Scan Page phase observation counts a stage shorter than one poll by its completed elapsed time', async () => {
  // OPS-003C (run 47272294216): a quick scan read its tags between two status polls, so the guide drew
  // "Read tags & metadata" only as complete, with its recorded elapsed time, and never as current.
  const vm = require('node:vm');
  const { ScanPage } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/scanPage.js')).href);
  class Element {
    constructor(label = '', progress = null) {
      this.textContent = label; this.hidden = false;
      this.title = { textContent: label };
      this.progress = progress === null ? null : { textContent: progress };
    }
    getBoundingClientRect() { return { width: 100, height: 30 }; }
    querySelector(selector) {
      return { strong: this.title, '[data-stage-progress]': this.progress }[selector] || null;
    }
  }
  const scanPage = Object.create(ScanPage.prototype);
  const loader = new Element();
  let current = [new Element('Discover files', '12 files found')];
  let complete = [];
  let inspect;
  scanPage.page = {
    async evaluateHandle(callback, selectors) {
      const observation = vm.runInNewContext(`(${callback.toString()})(selectors)`, {
        selectors, HTMLElement: Element,
        getComputedStyle: () => ({ display: 'block', visibility: 'visible' }),
        document: {
          documentElement: {},
          querySelector: (selector) => (selector === scanPage.loaderSelector ? loader : null),
          querySelectorAll: (selector) => ({
            [scanPage.currentPhaseSelector]: current, [scanPage.completePhaseSelector]: complete,
          }[selector] || []),
        },
        MutationObserver: class { constructor(callback) { inspect = callback; } observe() {} disconnect() {} },
      });
      return { evaluate: async (read) => read(observation), dispose: async () => {} };
    },
  };
  const observation = await scanPage.startPhaseObservation();
  // The next render already shows covers: discover and metadata ran, the skipped relations did not.
  current = [new Element('Update cover art', '0 of 4 albums checked')];
  complete = [
    new Element('Discover files', 'elapsed 1s'),
    new Element('Read tags & metadata', 'elapsed 0s'),
    new Element('Refresh artist relations', ''),
  ];
  inspect();
  const { titles } = await observation.finish();
  assert.deepEqual([...titles], ['Discover files', 'Update cover art', 'Read tags & metadata']);
});

test('dedicated scan action acceptance follows the current secondary Browse and quiet Cancel GalleryBar', async () => {
  const source = read('tests/e2e/actions/scanPageActions.js').replace(/^import .*;\r?$/gm, '').replace('export class ', 'class ');
  const Actions = require('node:vm').runInNewContext(`${source}\nScanPageActions`, {
    URL,
    expect: (value) => ({
      toBeVisible: () => assert.equal(value.visible, true),
      toBeHidden: () => assert.equal(value.visible, false),
      toBe: (expected) => assert.equal(value, expected),
      toHaveText: (text) => assert.equal(value.text, text),
      toHaveClass: (pattern) => assert.match(value.className, pattern),
      toBeLessThanOrEqual: (right) => assert.ok(value <= right, `${value} exceeds ${right}`),
      not: { toBeNull: () => assert.notEqual(value, null) },
    }),
  });
  const page = {
    actions: { visible: true },
    browseButton: { visible: true, text: 'Browse Library', className: 'ui-button ui-button--secondary' },
    cancelButton: { visible: true, text: 'Cancel Scan', className: 'ui-button ui-button--quiet' },
    readActionPresentation: async () => ({ browseBounds: { x: 100, width: 100 }, cancelBounds: { x: 210, width: 90 } }),
  };
  const actions = new Actions(page);
  await actions.expectDedicatedScanActions('Cancel Scan');
  page.cancelButton.text = 'Cancel Full Rescan';
  await actions.expectDedicatedScanActions('Cancel Full Rescan');
  page.cancelButton.className = 'ui-button ui-button--secondary';
  await assert.rejects(() => actions.expectDedicatedScanActions('Cancel Full Rescan'));
  let observeRequest;
  const request = { method: () => 'POST', url: () => 'http://127.0.0.1/cancel-refresh-api' };
  const response = { request: () => request, url: request.url, ok: () => true, json: async () => ({ ok: true, cancelled: true }) };
  page.page = {
    on: (event, listener) => { assert.equal(event, 'request'); observeRequest = listener; },
    off: (event, listener) => { assert.equal(event, 'request'); assert.equal(listener, observeRequest); },
    waitForResponse: async (predicate) => { assert.ok(predicate(response)); return response; },
  };
  page.cancelButton.click = async () => { observeRequest(request); page.cancelButton.visible = false; };
  actions.waitForPhaseTitle = async (title) => assert.equal(title, 'Your local library is ready.');
  await actions.cancelActiveScan('Cancel Full Rescan');
});

test('Scan Page exit readiness checks every hidden control in one browser condition', () => {
  const actions = read('tests/e2e/actions/scanPageActions.js');
  const method = actions.match(
    /async waitForDedicatedPageHidden\(options = \{\}\) \{([\s\S]*?)\n  \}/u,
  );

  assert.ok(method, 'ScanPageActions must expose dedicated-page hidden readiness.');
  assert.match(method[1], /waitForPageCondition/u);
  assert.match(method[1], /loaderSelector/u);
  assert.match(method[1], /backButtonSelector/u);
  assert.match(method[1], /cancelButtonSelector/u);
  assert.match(method[1], /browseButtonSelector/u);
  assert.doesNotMatch(method[1], /await expect\(/u);
  assert.doesNotMatch(method[1], /await this\.waitForHidden/u);
});

test('incremental scan actions expose separate busy and completion boundaries', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/appBarActions.js')).href;
  const { AppBarActions } = await import(moduleUrl);
  const interactions = [];
  const refreshResponse = {
    request: () => ({ method: () => 'POST' }),
    ok: () => true,
    status: () => 200,
    url: () => 'http://127.0.0.1:4173/refresh-api',
  };
  const completedScanStatus = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: true,
    scan_outcome: 'completed',
    last_error: null,
  };
  const actions = new AppBarActions({
    page: {
      url: () => 'http://127.0.0.1:4173/',
      context: () => ({
        async cookies() {
          return [{
            name: '__Host-album_haven_session',
            value: 'scan-session',
            domain: '127.0.0.1',
            path: '/',
          }];
        },
      }),
      request: {
        async get(pathname, options) {
          assert.equal(pathname, 'http://127.0.0.1:4173/status');
          assert.deepEqual(options, {
            headers: { Cookie: '__Host-album_haven_session=scan-session', Connection: 'close' },
          });
          interactions.push('status-probe');
          return {
            ok: () => true,
            status: () => 200,
            async json() { return completedScanStatus; },
          };
        },
      },
      async waitForResponse(predicate) {
        assert.equal(predicate(refreshResponse), true);
        interactions.push('refresh-response-armed');
        return refreshResponse;
      },
    },
    scanIndicator: {
      async click() { interactions.push('click'); },
      async getAttribute(name) {
        assert.equal(name, 'class');
        return 'scan-indicator is-busy';
      },
    },
    scanIndicatorSelector: '#scan-indicator',
    async waitForPageCondition(predicate, options, selector) {
      interactions.push({ predicate: String(predicate), options, selector });
    },
  });

  await actions.triggerIncrementalScanAndWaitForBusy();
  assert.equal(await actions.readIncrementalScanBusyState(), true);
  await actions.waitForIncrementalScanComplete({ timeout: 12345 });

  assert.equal(interactions[0], 'refresh-response-armed');
  assert.equal(interactions[1], 'click');
  assert.match(interactions[2].predicate, /is-busy/);
  assert.deepEqual(interactions[2].options, { timeout: 10000 });
  assert.equal(interactions[3], 'status-probe');
  assert.equal(interactions[2].selector, '#scan-indicator');
});

test('incremental scan completion waits for the browser post-scan view refresh', async () => {
  const actionSource = read('tests/e2e/actions/appBarActions.js');
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/appBarActions.js')).href;
  const { AppBarActions } = await import(moduleUrl);
  const interactions = [];
  const actions = new AppBarActions({});
  actions.triggerIncrementalScanAndWaitForBusy = async () => {
    interactions.push('scan-busy');
  };
  actions.waitForIncrementalScanComplete = async (options) => {
    interactions.push(['backend-idle', options]);
  };
  actions.waitForIncrementalScanUiSettled = async (options) => {
    interactions.push(['browser-view-settled', options]);
  };

  await actions.triggerIncrementalScanAndWait({ timeout: 54321 });

  assert.deepEqual(interactions, [
    'scan-busy',
    ['backend-idle', { timeout: 54321 }],
    ['browser-view-settled', { timeout: 54321 }],
  ]);
  const settlementMethod = actionSource.slice(
    actionSource.indexOf('async waitForIncrementalScanUiSettled'),
    actionSource.indexOf('async triggerIncrementalScanAndWaitForBusy'),
  );
  assert.match(settlementMethod, /activeViewRequestUrl/);
  assert.match(settlementMethod, /pendingScanCompletionViewRefresh/);
  assert.match(settlementMethod, /pendingScanCompletionViewRefreshRetryScheduled/);
});

test('functional browser requests explicitly carry secure loopback session cookies', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/authenticatedPageRequest.js'),
  ).href;
  const { authenticatedPageGet } = await import(moduleUrl);
  const observed = [];
  const page = {
    url: () => 'http://127.0.0.1:4173/library',
    context: () => ({
      async cookies() {
        return [
          {
            name: '__Host-album_haven_session',
            value: 'opaque-session',
            domain: '127.0.0.1',
            path: '/',
          },
          {
            name: 'album_haven_session_csrf',
            value: 'csrf-token',
            domain: '127.0.0.1',
            path: '/',
          },
        ];
      },
    }),
    request: {
      async get(url, options) {
        observed.push({ url, options });
        return { ok: () => true };
      },
    },
  };

  await authenticatedPageGet(page, '/status', {
    headers: { Accept: 'application/json' },
    timeout: 1234,
  });

  assert.deepEqual(observed, [{
    url: 'http://127.0.0.1:4173/status',
    options: {
      headers: {
        Accept: 'application/json',
        Cookie: '__Host-album_haven_session=opaque-session; album_haven_session_csrf=csrf-token',
        Connection: 'close',
      },
      timeout: 1234,
    },
  }]);
  await assert.rejects(
    authenticatedPageGet(page, 'https://example.com/status'),
    /same-origin production route/u,
  );
});

test('rating authority E2E action observes the real view-data response without interception', async () => {
  const actionModuleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/searchToolbarActions.js'),
  ).href;
  const helperModuleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/albumRatingAuthorityHelpers.js'),
  ).href;
  const [{ SearchToolbarActions }, { readAlbumRatingAuthority }] = await Promise.all([
    import(actionModuleUrl),
    import(helperModuleUrl),
  ]);
  const interactions = [];
  const payload = {
    artist_groups: [{
      artist: 'Album Rating Contract',
      albums: [{
        name: 'Rating Numeric Authority',
        tag_album_rating: 3,
        album_preference: { rating: 8 },
        gallery_list_block: { summary: { album_preference: { rating: 8 } } },
      }],
    }],
  };
  const response = {
    request: () => ({ method: () => 'GET' }),
    ok: () => true,
    url: () => 'http://127.0.0.1:4173/view-data?q=Rating+Numeric+Authority&surface=albums',
    json: async () => payload,
  };
  const actions = new SearchToolbarActions({
    page: {
      async waitForResponse(predicate) {
        assert.equal(predicate(response), true);
        interactions.push('response-armed');
        return response;
      },
    },
    input: {
        async click() { interactions.push('focus'); },
      async fill(value) { interactions.push(`fill:${value}`); },
      async press(value) { interactions.push(`press:${value}`); },
    },
  });

  const observedPayload = await actions.searchAndReadViewDataPayload(
    'Rating Numeric Authority',
    { submitWithEnter: true },
  );

  assert.deepEqual(interactions, [
    'response-armed',
      'focus',
    'fill:Rating Numeric Authority',
    'press:Enter',
  ]);
  assert.deepEqual(readAlbumRatingAuthority(observedPayload, 'Rating Numeric Authority'), {
    appRating: 8,
    summaryAppRating: 8,
    tagRating: 3,
  });
  assert.doesNotMatch(read('tests/e2e/specs/albumRatings.spec.js'), /page\.route\s*\(/);
});

test('base failure artifacts do not rewrite the running application timers', () => {
  const fixtures = read('tests/e2e/support/baseFixtures.js');
  assert.doesNotMatch(fixtures, /stopPageBackgroundActivity/);
  assert.doesNotMatch(fixtures, /window\.(?:setTimeout|setInterval|requestAnimationFrame)\s*=/);
  assert.doesNotMatch(fixtures, /page\.evaluate\s*\(/);
});

test('gallery POM exact-name contracts cannot confuse Neal Morse with related project names', () => {
  const albumCard = read('tests/e2e/poms/albumCard.js');
  const galleryPage = read('tests/e2e/poms/galleryPage.js');

  for (const source of [albumCard, galleryPage]) {
    assert.match(source, /function exactNormalizedText\(value\)/);
    assert.match(source, /new RegExp\(`\^\\\\s\*/);
  }
  assert.doesNotMatch(albumCard, /hasText: artistName/);
  assert.doesNotMatch(albumCard, /hasText: albumName/);
  assert.doesNotMatch(galleryPage, /hasText: artistHeading/);
});

test('Last.fm production path selects its named fixture album before opening or playing', () => {
  const spec = read('tests/e2e/specs/lastfmProductionPath.spec.js');
  const helper = read('tests/e2e/helpers/lastfmProviderHelpers.js');
  const fixture = read('tests/e2e/support/isolatedLibraryApp.py');

  assert.match(helper, /artist: 'Album Haven Last\.fm Fixture'/);
  assert.match(helper, /album: 'Signed Scrobble Journey'/);
  assert.match(helper, /track: 'Fake Loop Source'/);
  assert.match(fixture, /LASTFM_SCROBBLE_ARTIST = "Album Haven Last\.fm Fixture"/);
  assert.match(fixture, /LASTFM_SCROBBLE_ALBUM = "Signed Scrobble Journey"/);
  assert.doesNotMatch(spec, /clickFirstAlbumDetails\(/);
  assert.match(
    spec,
    /selectSidebarArtistByName\(LASTFM_PLAYBACK_TARGET\.artist\)[\s\S]*clickAlbumDetailsByArtistAndAlbum\([\s\S]*LASTFM_PLAYBACK_TARGET\.artist,[\s\S]*LASTFM_PLAYBACK_TARGET\.album,[\s\S]*readTrackAt\(LASTFM_SCROBBLE_TRACK\.index\)[\s\S]*playTrackAtAndWaitForLastfmJourney\(LASTFM_SCROBBLE_TRACK\.index/,
  );
  assert.doesNotMatch(spec, /\.locator\s*\(|\.evaluate\s*\(|page\.route\s*\(/);
});

test('consecutive Last.fm evidence observes through the stop boundary and proves completion identities', () => {
  const actions = read('tests/e2e/actions/trackModalActions.js');
  const spec = read('tests/e2e/specs/lastfmProductionPath.spec.js');

  assert.match(
    actions,
    /toHaveAttribute\('aria-label', 'Pause track'[\s\S]*followingTrackButton\.click\(\)[\s\S]*toHaveAttribute\('aria-label', 'Play track'\)[\s\S]*waitForStableExactJourneys\([\s\S]*journeyObserver\.stop\(\)/,
  );
  assert.match(
    actions,
    /page\.on\('request', onRequest\)[\s\S]*page\.on\('response', onResponse\)[\s\S]*page\.on\('requestfinished', onRequestFinished\)[\s\S]*page\.on\('requestfailed', onRequestFailed\)/,
  );
  assert.doesNotMatch(
    actions,
    /if \(await followingTrackButton\.count\(\)\)/,
  );
  assert.match(
    spec,
    /expect\(journeys\.completions\)\.toHaveLength\(playedTitles\.length\)/,
  );
  assert.match(
    spec,
    /completionStartedAt\.every\(\(startedAt\) => startedAt\.length > 0\)[\s\S]*new Set\(completionStartedAt\)\.size[\s\S]*completionStartedAt\.slice\(1\)\)\.toEqual\(scrobbleStartedAt\)/,
  );
});

test('Space playback E2E requires a foreground player and POM-owned focused-control paths', () => {
  const spec = read('tests/e2e/specs/playerOverlaySpaceShortcut.spec.js');
  const globalPlayerActions = read('tests/e2e/actions/globalPlayerActions.js');
  const globalPlayer = read('tests/e2e/poms/globalPlayer.js');
  const coverLookupActions = read('tests/e2e/actions/coverLookupActions.js');
  const settingsActions = read('tests/e2e/actions/settingsModalAppBarActions.js');
  const trackModalActions = read('tests/e2e/actions/trackModalActions.js');
  const trackModal = read('tests/e2e/poms/trackModal.js');

  assert.match(
    spec,
    /waitForCurrentTrack\([\s\S]*expectVisiblePlayer\(\)[\s\S]*expectForegroundPlayerAndToggle\('albumDetails'[\s\S]*expectForegroundPlayerAndToggle\('notifications'[\s\S]*expectForegroundPlayerAndToggle\('settings'/,
  );
  assert.match(
    globalPlayerActions,
    /expectVisiblePlayer\(options = \{\}\)[\s\S]*globalPlayer\.player\)\.toBeVisible/,
  );
  assert.match(
    globalPlayerActions,
    /expectForegroundPlayerAndToggle\(surfaceName, expectedState[\s\S]*readForegroundLaneCheckpoint\(surfaceName\)[\s\S]*playButton\.click\(\{ trial: true \}\)[\s\S]*playButton\.click\(\)[\s\S]*expect\(surface\)\.toBeVisible/,
  );
  assert.match(
    globalPlayer,
    /readForegroundLaneCheckpoint\(surfaceName\)[\s\S]*player\.boundingBox\(\)[\s\S]*surface\.boundingBox\(\)[\s\S]*viewportSize\(\)/,
  );
  assert.match(
    coverLookupActions,
    /pressSpaceOnFocusedDrawerOpener\([\s\S]*closeDrawer\([\s\S]*drawerButton\.focus\(\)[\s\S]*toBeFocused\(\)[\s\S]*drawerButton\.press\('Space'\)[\s\S]*afterSpace[\s\S]*waitForDrawerState\(false/,
  );
  assert.match(
    coverLookupActions,
    /pressSpaceOnFocusedDrawerClose\([\s\S]*drawerCloseButton\.focus\(\)[\s\S]*toBeFocused\(\)[\s\S]*drawerCloseButton\.press\('Space'\)[\s\S]*afterSpace[\s\S]*waitForDrawerState\(true/,
  );
  assert.match(
    settingsActions,
    /pressSpaceOnFocusedSettingsOpener\([\s\S]*waitForClosed\([\s\S]*settingsButton\.focus\(\)[\s\S]*toBeFocused\(\)[\s\S]*settingsButton\.press\('Space'\)[\s\S]*afterSpace[\s\S]*accountMenu\)\.toBeHidden[\s\S]*settingsButton\)\.toBeFocused/,
  );
  assert.match(
    settingsActions,
    /pressSpaceOnFocusedSettingsClose\([\s\S]*closeButton\.focus\(\)[\s\S]*toBeFocused\(\)[\s\S]*closeButton\.press\('Space'\)[\s\S]*afterSpace[\s\S]*waitForOpen/,
  );
  assert.match(
    trackModalActions,
    /pressSpaceOnFocusedCloseControl\([\s\S]*closeButton\.focus\(\)[\s\S]*toBeFocused\(\)[\s\S]*closeButton\.press\('Space'\)[\s\S]*afterSpace[\s\S]*waitForLoadedSummary/,
  );
  assert.match(
    spec,
    /openCoverLightbox\(\)[\s\S]*expectFullCoverAbovePlayer\(\)[\s\S]*pressSpaceOnFocusedLightboxClose\([\s\S]*closeCoverLightbox\(\)/,
  );
  assert.match(
    trackModal,
    /readFullCoverLayerCheckpoint\(\)[\s\S]*getBoundingClientRect\(\)[\s\S]*elementFromPoint\(playerCenterX, playerCenterY\)[\s\S]*playerCenterCoveredByLightbox/,
  );
  assert.match(
    trackModalActions,
    /expectFullCoverAbovePlayer\(options = \{\}\)[\s\S]*readFullCoverLayerCheckpoint\(\)[\s\S]*playerCenterCoveredByLightbox\)\.toBe\(true\)/,
  );
  assert.match(
    trackModalActions,
    /pressSpaceOnFocusedLightboxClose\([\s\S]*lightboxCloseButton\.focus\(\)[\s\S]*toBeFocused\(\)[\s\S]*lightboxCloseButton\.press\('Space'\)[\s\S]*afterSpace[\s\S]*lightbox\)\.toBeVisible[\s\S]*lightboxCloseButton\)\.toBeFocused/,
  );
  assert.match(globalPlayerActions, /timeline\.focus\(\)[\s\S]*timeline\)\.toBeFocused\(\)[\s\S]*timeline\.press\('Space'\)/);
  assert.doesNotMatch(spec, /\.locator\s*\(|\.evaluate\s*\(|page\.keyboard|\.press\(['"]Space['"]\)/);
});

test('full-size artwork E2E owns resting and keyboard-focus presentation checks', () => {
  const spec = read('tests/e2e/specs/galleryCoverStability.spec.js');
  const trackModalActions = read('tests/e2e/actions/trackModalActions.js');

  assert.match(
    trackModalActions,
    /expectCoverLightboxKeyboardFocusPresentation\([\s\S]*outline-style[\s\S]*lightboxCloseButton\.press\('Tab'\)[\s\S]*expectKeyboardRing\(this\.trackModal\.lightboxPreviousButton\)[\s\S]*lightboxPreviousButton\.press\('Tab'\)[\s\S]*expectKeyboardRing\(this\.trackModal\.lightboxNextButton\)[\s\S]*lightboxNextButton\.press\('Tab'\)[\s\S]*expectKeyboardRing\(this\.trackModal\.lightboxCloseButton\)/,
  );
  assert.match(
    spec,
    /expectCoverLightboxNavigationAvailable\(\)[\s\S]*expectCoverLightboxKeyboardFocusPresentation\(\)/,
  );
});

test('player artwork search-context E2E restores playback through an action-owned reload', () => {
  const spec = read('tests/e2e/specs/playerArtworkSearchContext.spec.js');
  const globalPlayerActions = read('tests/e2e/actions/globalPlayerActions.js');

  assert.match(
    spec,
    /reloadAndWaitForRestoredTrack\([\s\S]*selectSidebarArtistByName\([\s\S]*openCurrentAlbumFromCover\(\)/,
  );
  assert.match(
    globalPlayerActions,
    /waitForReloadPlaybackOutcome\(/,
  );
  assert.match(globalPlayerActions, /requireAutoplay/);
  assert.match(globalPlayerActions, /resumeIfPaused\(/);
  assert.match(globalPlayerActions, /reloadOutcome:\s*'blocked-resumed'/);
  assert.doesNotMatch(spec, /\.reload\s*\(|\bpage\./);
});

test('cover lookup and loop journeys select exact seeded albums before feature actions', () => {
  const galleryActions = read('tests/e2e/actions/galleryActions.js');
  const albumCard = read('tests/e2e/poms/albumCard.js');
  const coverLookupActions = read('tests/e2e/actions/coverLookupActions.js');
  const coverLookupFixtureData = read('tests/e2e/helpers/coverLookupFixtureData.js');
  const coverLookupProviderHelpers = read('tests/e2e/helpers/coverLookupProviderHelpers.js');
  const isolatedLibraryApp = read('tests/e2e/support/isolatedLibraryApp.py');
  const coverLookup = read('tests/e2e/specs/coverLookup.spec.js');
  const loops = read('tests/e2e/specs/loops.functional.spec.js');

  assert.match(galleryActions, /selectAlbumDetailsByIdentity\(expected/);
  assert.match(galleryActions, /albumCard\.clickDetailsByIdentity\(artist, album, year\)/);
  assert.match(albumCard, /const card = this\.cardByIdentity\(artistName, albumName, year\);/);
  assert.doesNotMatch(coverLookup, /clickFirstAlbumDetails\(/);
  assert.match(coverLookup, /COVER_LOOKUP_TEST_TARGETS/);
  assert.match(coverLookupFixtureData, /manualProviderCover[\s\S]*artist: 'Synthetic Cover Artist'[\s\S]*album: 'Canonical Cover Fixture'[\s\S]*year: '2026'/);
  assert.match(coverLookupFixtureData, /canonicalPersistence[\s\S]*artist: 'Mastodon'[\s\S]*album: 'Crack The Skye'[\s\S]*year: '2009'/);
  assert.match(coverLookupFixtureData, /notificationNoResult[\s\S]*artist: 'Flaming Row'[\s\S]*album: 'The Pure Shine'[\s\S]*year: '2019'/);
  assert.match(coverLookup, /manualProviderCover: MANUAL_PROVIDER_COVER[\s\S]*Object\.values\(MANUAL_PROVIDER_COVER\)\.join\(' - '\)/);
  assert.match(coverLookupFixtureData, /notificationActioned[\s\S]*notificationFailed[\s\S]*cancelClear[\s\S]*notificationActive/);
  assert.match(
    coverLookup,
    /waitForTaskStatus\(actionedTaskTitle, \/\^\(\?:\\d\+ \)\?covers found\$\/u\)[\s\S]*waitForTaskStatus\(noResultTaskTitle, 'No covers found'\)[\s\S]*waitForTaskStatus\(failedTaskTitle, 'Lookup failed'\)[\s\S]*clearFinishedTasksAndPreserveActive\([\s\S]*\[actionedTaskTitle\],[\s\S]*activeTaskTitle[\s\S]*reloadAndOpenDrawer\(\)[\s\S]*waitForTaskActive\(activeTaskTitle\)[\s\S]*expectTaskHiddenImmediately\(actionedTaskTitle\)[\s\S]*waitForTaskStatus\(noResultTaskTitle, 'No covers found'\)[\s\S]*waitForTaskStatus\(failedTaskTitle, 'Lookup failed'\)[\s\S]*clearTaskAndExpectImmediateRemoval\(noResultTaskTitle\)[\s\S]*clearTaskAndExpectImmediateRemoval\(failedTaskTitle\)/,
  );
  assert.match(
    coverLookupActions,
    /clearFinishedTasksAndPreserveActive\(finishedTaskTitles, activeTaskTitle[\s\S]*clear-completed[\s\S]*for \(const taskTitle of finishedTaskTitles\)[\s\S]*expectTaskHiddenImmediately\(taskTitle\)[\s\S]*taskCardByTitle\(activeTaskTitle\)[\s\S]*waitForTaskActive\(activeTaskTitle/,
  );
  assert.match(
    coverLookup,
    /FTC-COVERS-013[\s\S]*holdLaterProviderFixture\(\)[\s\S]*waitForLaterProviderFixtureBlocked\(\)[\s\S]*waitForPartialRemoteCandidates\(\)[\s\S]*waitForTaskActive\(taskTitle\)[\s\S]*selectFirstRemoteCoverAndSave\(\{[\s\S]*?stableCoverLocator:\s*trackModalActions\.trackModal\.detailedCoverImage,[\s\S]*?\}\)[\s\S]*waitForTaskStatus\(taskTitle, '1 covers found'[\s\S]*releaseLaterProviderFixture\(\)[\s\S]*reloadAndOpenDrawer\(\)/,
  );
  assert.match(coverLookup, /selectedRemoteCover = selection\.candidate[\s\S]*modal\.activeLocalCover\.coverPath\)\.toMatch\(\/\[\\\\\/\]cover\\\.jpg\$\/i\)/);
  assert.match(
    coverLookup,
    /selectedRemoteCandidateId = selection\.candidateId[\s\S]*readRemoteCandidateEvidence\([\s\S]*selectedRemoteCandidateId[\s\S]*persistedSelectedRemoteCover\.sha256[\s\S]*selectedRemoteCover\.sha256/,
  );
  assert.doesNotMatch(coverLookup, /modal\.firstRemoteMatch\.sha256/);
  assert.match(coverLookupActions, /readRemoteCandidateEvidence\(candidateId/);
  assert.match(
    coverLookupActions,
    /async startSearch\(options = \{\}\)[\s\S]*waitForResponse\([\s\S]*\/utilities\/cover-lookup\/start[\s\S]*Promise\.all\([\s\S]*findBetterButton\.click\(\)[\s\S]*response\.json\(\)[\s\S]*response\.ok\(\)[\s\S]*payload\?\.ok/,
  );
  assert.match(coverLookupActions, /readCoverLookupProviderEvidence[\s\S]*isCoverLookupCancellationSettledBeforeArchiveWork/);
  assert.match(coverLookupProviderHelpers, /musicbrainzStarted <= 2[\s\S]*cover_art_archive_requests === 0/);
  assert.match(coverLookupProviderHelpers, /Refusing to control a non-loopback cover provider fixture/);
  assert.match(
    coverLookup,
    /FTC-COVERS-022[\s\S]*holdCandidateImageFixture\(\)[\s\S]*openCoverLookupAndReadRequestOrder\(\)[\s\S]*waitForCandidateImageFixtureBlocked\(\)[\s\S]*closeModal\(\)[\s\S]*openCoverLookupAndReadRequestOrder\(\)[\s\S]*candidate_image_released\)\.toBe\(false\)[\s\S]*releaseCandidateImageFixture\(\)[\s\S]*readRemoteCandidateEvidence\(appleCandidate\.id\)/,
  );
  assert.match(
    coverLookupActions,
    /holdCandidateImageFixture\(\)[\s\S]*'hold-candidate-images'[\s\S]*waitForCandidateImageFixtureBlocked\(options[\s\S]*candidate_image_requests[\s\S]*candidate_image_released/,
  );
  assert.match(
    coverLookupProviderHelpers,
    /export async function setCoverLookupCandidateImageGate[\s\S]*method: 'POST'[\s\S]*JSON\.stringify\(\{ action \}\)/,
  );
  assert.match(isolatedLibraryApp, /cover_lookup_later_provider_gate\.wait\(\)/);
  assert.match(isolatedLibraryApp, /cover_lookup_candidate_image_gate\.wait\(\)/);
  assert.match(isolatedLibraryApp, /release_cover_lookup_later_provider\(\)[\s\S]*self\._server\.shutdown\(\)/);
  assert.doesNotMatch(loops, /clickFirstAlbumDetails\(/);
  assert.match(loops, /album: 'Signed Scrobble Journey'/);
  assert.match(loops, /expect\(selectedTrack\.title\)\.toBe\(LOOP_TRACK_TITLE\)/);
  assert.match(
    loops,
    /waitForCurrentTrack\([\s\S]*waitForPlaybackState\([\s\S]*readCurrentPlaybackSummary\([\s\S]*trackModalActions\.close\(\)/,
  );
});

test('FTC-COVERS-007 alert-placement scenario cleans its completed lookup state', () => {
  const spec = read('tests/e2e/specs/coverLookup.spec.js');
  const scenarioTitle = 'FTC-COVERS-007 lookup-start alert does not reposition the cover modal';
  const scenarioMarker = `test('${scenarioTitle}',`;
  const nextScenarioMarker = "test('FTC-COVERS-007 bulk clear removes chosen covers and preserves unresolved work',";
  const scenarioStart = spec.indexOf(scenarioMarker);
  assert.ok(scenarioStart >= 0, `Expected exact scenario title: ${scenarioTitle}`);
  assert.equal(
    spec.indexOf(scenarioMarker, scenarioStart + scenarioMarker.length),
    -1,
    `Expected one exact scenario title: ${scenarioTitle}`,
  );
  const scenarioEnd = spec.indexOf(nextScenarioMarker, scenarioStart + scenarioMarker.length);
  assert.ok(
    scenarioEnd > scenarioStart,
    'Expected the notification-state scenario to bound the alert-placement scenario.',
  );
  const scenario = spec.slice(scenarioStart, scenarioEnd);

  assert.match(
    scenario,
    /let taskTitle = '';[\s\S]*selectAlbumDetailsByIdentity\(NOTIFICATION_ACTIONED_TARGET\)[\s\S]*taskTitle = NOTIFICATION_ACTIONED_TARGET\.album;[\s\S]*expect\(taskTitle\)\.not\.toEqual\(''\);[\s\S]*startSearchAndReadToastPlacement\(\)[\s\S]*waitForTaskStatus\(taskTitle, \/\^\[1-9\]\\d\* covers\? found\$\/\)[\s\S]*clearTaskAndExpectImmediateRemoval\(taskTitle\)[\s\S]*waitForDrawerEmpty\(\)[\s\S]*setProviderFixtureMode\('normal'\)/u,
  );
});

test('FTC-COVERS-017 keeps primary and other-art provider evidence independent after completion and reload', () => {
  const spec = read('tests/e2e/specs/coverLookup.spec.js');
  const scenarioTitle = 'FTC-COVERS-017 manual lookup progressively retains provider alternatives';
  const scenarioMarker = `test('${scenarioTitle}',`;
  const nextScenarioMarker = "test('FTC-COVERS-020 provider deadline keeps candidates found by earlier services',";
  const scenarioStart = spec.indexOf(scenarioMarker);
  assert.ok(scenarioStart >= 0, `Expected exact scenario title: ${scenarioTitle}`);
  assert.equal(
    spec.indexOf(scenarioMarker, scenarioStart + scenarioMarker.length),
    -1,
    `Expected one exact scenario title: ${scenarioTitle}`,
  );
  const scenarioEnd = spec.indexOf(nextScenarioMarker, scenarioStart + scenarioMarker.length);
  assert.ok(
    scenarioEnd > scenarioStart,
    'Expected FTC-COVERS-020 to bound the progressive-provider scenario.',
  );
  const scenario = spec.slice(scenarioStart, scenarioEnd);

  for (const providerGroup of ['discogsGroup', 'archiveGroup']) {
    assert.match(
      scenario,
      new RegExp(`expect\\(${providerGroup}\\.cards\\)\\.toBeGreaterThanOrEqual\\(1\\)`),
    );
    assert.match(
      scenario,
      new RegExp(`expect\\(${providerGroup}\\.otherArtCards\\)\\.toBeGreaterThanOrEqual\\(1\\)`),
    );
  }
  for (const providerGroup of ['restoredDiscogsGroup', 'restoredArchiveGroup']) {
    assert.match(
      scenario,
      new RegExp(`expect\\(${providerGroup}\\.cards\\)\\.toBeGreaterThanOrEqual\\(1\\)`),
    );
    assert.match(
      scenario,
      new RegExp(`expect\\(${providerGroup}\\.otherArtCards\\)\\.toBeGreaterThanOrEqual\\(1\\)`),
    );
  }
});

test('FTC-COVERS-017 reads each remote candidate set from one atomic browser snapshot', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js'),
  ).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const selectors = {
    image: '.cover-lookup-art-preview-image',
    name: '.cover-lookup-art-name',
    resolution: '.cover-lookup-art-resolution',
    source: '.cover-lookup-art-source',
  };
  const card = ({ id, imageSrc, name, resolution, selected, source, suggested }) => {
    const descendants = new Map([
      [selectors.image, { getAttribute: (attribute) => (attribute === 'src' ? imageSrc : null) }],
      [selectors.name, { textContent: name }],
      [selectors.resolution, { textContent: resolution }],
      [selectors.source, { textContent: source }],
    ]);
    return {
      classList: {
        contains: (className) => (className === 'is-active' && selected) || (className === 'is-suggested' && suggested),
      },
      getAttribute: (attribute) => (attribute === 'data-select-remote-cover' ? id : null),
      querySelector: (selector) => descendants.get(selector) || null,
    };
  };
  const snapshot = [
    card({
      id: 'manual:https://covers.example/selected.jpg',
      imageSrc: 'https://covers.example/selected.jpg',
      name: 'Selected manual cover',
      resolution: '2937x6819',
      selected: true,
      source: 'Manual URL',
      suggested: false,
    }),
    card({
      id: 'coverartarchive:release-017:booklet',
      imageSrc: 'https://covers.example/booklet.jpg',
      name: 'Booklet',
      resolution: '1200x1200',
      selected: false,
      source: 'Cover Art Archive',
      suggested: true,
    }),
  ];
  let evaluateAllCalls = 0;
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({
    page,
    remoteCoverCards: {
      async count() {
        assert.fail('readRemoteCandidateSummaries must not split one snapshot across count() and nth() calls');
      },
      async evaluateAll(pageFunction, argument) {
        evaluateAllCalls += 1;
        return pageFunction(snapshot, argument);
      },
      nth() {
        assert.fail('readRemoteCandidateSummaries must not read cards through sequential nth() calls');
      },
    },
    remoteCoverImageWithinCardSelector: selectors.image,
    remoteCoverNameWithinCardSelector: selectors.name,
    remoteCoverResolutionWithinCardSelector: selectors.resolution,
    remoteCoverSourceWithinCardSelector: selectors.source,
  });

  assert.deepEqual(await actions.readRemoteCandidateSummaries(), [
    {
      id: 'manual:https://covers.example/selected.jpg',
      imageSrc: 'https://covers.example/selected.jpg',
      name: 'Selected manual cover',
      resolution: '2937x6819',
      selected: true,
      source: 'Manual URL',
      suggested: false,
    },
    {
      id: 'coverartarchive:release-017:booklet',
      imageSrc: 'https://covers.example/booklet.jpg',
      name: 'Booklet',
      resolution: '1200x1200',
      selected: false,
      source: 'Cover Art Archive',
      suggested: true,
    },
  ]);
  assert.equal(evaluateAllCalls, 1, 'The action must capture one browser-side candidate snapshot.');
});

test('cover lookup provider gate cleanup stays fixture-owned after a failed scenario', async () => {
  const coverLookupActions = read('tests/e2e/actions/coverLookupActions.js');
  const baseFixtures = read('tests/e2e/support/baseFixtures.js');
  const resetProviderFixture = coverLookupActions.match(
    /async resetProviderFixture\(\) \{([\s\S]*?)\n  \}\n\n  async setProviderFixtureMode/u,
  );

  assert.ok(resetProviderFixture, 'CoverLookupActions must retain a bounded provider-reset action.');
  assert.match(
    coverLookupActions,
    /laterProviderFixtureHeld = false[\s\S]*candidateImageFixtureHeld = false[\s\S]*providerFixtureMode = 'no-results'[\s\S]*holdLaterProviderFixture\(\)[\s\S]*laterProviderFixtureHeld = true[\s\S]*releaseLaterProviderFixture\(\)[\s\S]*if \(this\.candidateImageFixtureHeld\)[\s\S]*releaseCandidateImageFixture\(\)[\s\S]*if \(this\.laterProviderFixtureHeld\)[\s\S]*'release-later-provider'[\s\S]*laterProviderFixtureHeld = false/,
  );
  assert.match(
    resetProviderFixture[1],
    /setCoverLookupProviderMode\(this\.coverLookup\.testInfo, 'no-results'\)[\s\S]*providerFixtureMode = 'no-results'[\s\S]*setCoverLookupProviderLatency\(this\.coverLookup\.testInfo, 0\)[\s\S]*providerFixtureLatencySeconds = 0/u,
  );
  assert.doesNotMatch(
    resetProviderFixture[1],
    /if \(this\.(?:providerFixtureMode|providerFixtureLatencySeconds)/u,
  );
  assert.match(
    baseFixtures,
    /coverLookupActions: async[\s\S]*try \{[\s\S]*await use\(actions\)[\s\S]*finally \{[\s\S]*const cleanupErrors = \[\][\s\S]*try \{[\s\S]*releaseLaterProviderFixture\(\)[\s\S]*catch \(error\) \{[\s\S]*cleanupErrors\.push\(\{ stage: 'release', error \}\)[\s\S]*try \{[\s\S]*resetProviderFixture\(\)[\s\S]*catch \(error\) \{[\s\S]*cleanupErrors\.push\(\{ stage: 'reset', error \}\)[\s\S]*cleanupErrors\.length[\s\S]*if \(!didTestFail\(testInfo\)\)[\s\S]*testInfo\.attach/,
  );

  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js'),
  ).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (_url, options) => {
    requests.push(JSON.parse(String(options?.body || '{}')));
    return {
      ok: true,
      status: 200,
      async json() { return {}; },
    };
  };

  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({
    page,
    testInfo: {
      config: {
        metadata: { providerBaseURL: 'http://127.0.0.1:4175' },
      },
    },
  });

  try {
    assert.equal(actions.providerFixtureMode, 'no-results');
    assert.equal(actions.providerFixtureLatencySeconds, 0);
    await actions.resetProviderFixture();
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.deepEqual(requests, [
    { action: 'set-mode', mode: 'no-results' },
    { action: 'set-itunes-search-delay', delay_seconds: 0 },
  ]);
});

test('releasing a later provider keeps normal mode until terminal fixture cleanup resets it', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js'),
  ).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({
      url: String(url),
      method: options?.method,
      body: JSON.parse(String(options?.body || '{}')),
    });
    return {
      ok: true,
      status: 200,
      async json() {
        return { mode: requests.at(-1).body.mode };
      },
    };
  };

  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({
    page,
    testInfo: {
      config: {
        metadata: { providerBaseURL: 'http://127.0.0.1:4175' },
      },
    },
  });

  try {
    assert.equal(actions.providerFixtureMode, 'no-results');
    await actions.setProviderFixtureMode('normal');
    actions.laterProviderFixtureHeld = true;
    await actions.releaseLaterProviderFixture();
    assert.equal(
      actions.providerFixtureMode,
      'normal',
      'Releasing the gate must not erase candidates from the request that was waiting behind it.',
    );
    await actions.resetProviderFixture();
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.deepEqual(requests.map(({ body }) => body), [
    { action: 'set-mode', mode: 'normal' },
    { action: 'release-later-provider' },
    { action: 'set-mode', mode: 'no-results' },
    { action: 'set-itunes-search-delay', delay_seconds: 0 },
  ]);
});

test('manual all-provider scenarios explicitly opt into normal provider results', () => {
  const spec = read('tests/e2e/specs/coverLookup.spec.js');
  const scenarios = [
    {
      title: 'FTC-COVERS-007 bulk clear removes chosen covers and preserves unresolved work',
      searchMarker: 'startSearchAndReadToastPlacement()',
    },
    {
      title: 'FTC-COVERS-036 notification cards keep independent album identity after cover save',
      searchMarker: 'enterManualUrls(',
    },
    {
      title: 'FTC-COVERS-013 partial cover results survive drawer reopen, save cancellation, and reload',
      searchMarker: 'holdLaterProviderFixture()',
    },
    {
      title: 'FTC-COVERS-017 manual lookup progressively retains provider alternatives',
      searchMarker: 'enterManualUrls(',
    },
    {
      title: 'FTC-COVERS-019 manual lookup leaves the user-owned cover unchanged before Save',
      searchMarker: 'startSearch()',
    },
  ];

  const missingOptIns = [];
  for (const { title, searchMarker } of scenarios) {
    const scenarioStart = spec.indexOf(`test('${title}',`);
    assert.ok(scenarioStart >= 0, `Expected exact scenario title: ${title}`);
    const scenarioEnd = spec.indexOf("\ntest('", scenarioStart + 1);
    const scenario = spec.slice(scenarioStart, scenarioEnd < 0 ? undefined : scenarioEnd);
    const optIn = scenario.indexOf("setProviderFixtureMode('normal')");
    const search = scenario.indexOf(searchMarker);
    assert.ok(search >= 0, `Expected ${title} to contain ${searchMarker}`);
    if (optIn < 0 || optIn >= search) missingOptIns.push(title);
  }
  assert.deepEqual(
    missingOptIns,
    [],
    'Every manual all-provider scenario must opt into normal results before searching.',
  );
});

test('automatic cover scans isolate the coverless candidate without weakening later improvement coverage', () => {
  const spec = read('tests/e2e/specs/coverLookup.spec.js');
  const coverlessTitle = 'FTC-COVERS-018 a new album the watcher finds gets an automatic lookup that applies the first acceptable cover and stops later providers, and an existing album with a user cover is never searched';
  const improvementTitle = 'FTC-COVERS-019 automatic improvement preserves a user-owned cover and clears after gallery open';

  const readScenario = (title) => {
    const marker = `test('${title}',`;
    const start = spec.indexOf(marker);
    assert.ok(start >= 0, `Expected exact scenario title: ${title}`);
    assert.equal(
      spec.indexOf(marker, start + marker.length),
      -1,
      `Expected one exact scenario title: ${title}`,
    );
    const end = spec.indexOf("\ntest('", start + marker.length);
    return spec.slice(start, end < 0 ? undefined : end);
  };

  const coverlessScenario = readScenario(coverlessTitle);
  const coverlessMode = coverlessScenario.indexOf(
    "setProviderFixtureMode('automatic-coverless')",
  );
  // Owner (2026-11-22): the automatic lookup runs for a new album the watcher finds, never a scan's whole library.
  const coverlessCopy = coverlessScenario.indexOf('createWatchedAlbumFixture(');
  assert.ok(coverlessMode >= 0, 'FTC-COVERS-018 must opt into the automatic-coverless provider mode.');
  assert.ok(
    coverlessCopy > coverlessMode,
    'FTC-COVERS-018 must isolate provider results before the watcher finds the new album.',
  );
  assert.doesNotMatch(coverlessScenario, /triggerIncremental|triggerFullRescan/u, 'FTC-COVERS-018 starts no scan.');
  assert.doesNotMatch(coverlessScenario, /setProviderFixtureMode\('automatic-scan'\)/u);

  const improvementScenario = readScenario(improvementTitle);
  const differentArtStep = improvementScenario.indexOf('suggestion-only');
  assert.ok(differentArtStep >= 0, 'Expected the bounded different-art improvement step.');
  const differentArtScenario = improvementScenario.slice(differentArtStep);
  const improvementMode = differentArtScenario.indexOf(
    "setProviderFixtureMode('automatic-scan')",
  );
  const coverRefreshIdleBoundary = differentArtScenario.indexOf(
    'waitForScanAndCoverRefreshIdle()',
  );
  const improvementScan = differentArtScenario.indexOf('triggerIncrementalScanAndWait()');
  assert.ok(
    coverRefreshIdleBoundary > improvementScan,
    'FTC-COVERS-019 must wait for its different-art cover refresh before reading the gallery.',
  );
  assert.ok(
    improvementMode >= 0 && improvementMode < improvementScan,
    'FTC-COVERS-019 must retain automatic-scan for its later Fixture09 different-art phase.',
  );
});

test('FTC-COVERS-018 proves an existing album with a user cover is never searched and keeps its cover', () => {
  const spec = read('tests/e2e/specs/coverLookup.spec.js');
  const coverLookupActions = read('tests/e2e/actions/coverLookupActions.js');
  const title = 'FTC-COVERS-018 a new album the watcher finds gets an automatic lookup that applies the first acceptable cover and stops later providers, and an existing album with a user cover is never searched';
  const scenarioStart = spec.indexOf(`test('${title}',`);
  assert.ok(scenarioStart >= 0, `Expected exact scenario title: ${title}`);
  const scenarioEnd = spec.indexOf("\ntest('", scenarioStart + title.length);
  const scenario = spec.slice(scenarioStart, scenarioEnd < 0 ? undefined : scenarioEnd);
  const watcherBoundary = scenario.indexOf('createWatchedAlbumFixture(');
  assert.ok(watcherBoundary >= 0, 'FTC-COVERS-018 must add its new album through the watcher.');

  const beforeWatcher = scenario.slice(0, watcherBoundary);
  assert.match(
    beforeWatcher,
    /selectAlbumDetailsByIdentityAndReadPayload\(\s*USER_OWNED_IMPROVEMENT_TARGET,?\s*\)/u,
  );
  assert.match(beforeWatcher, /neutralBaselineAlbum\s*=\s*opened\.album/u);
  assert.match(beforeWatcher, /expect\(neutralBaselineAlbum\.cover_selection_origin\)\.toBe\('user'\)/u);
  assert.match(beforeWatcher, /expect\(neutralBaselineAlbum\.local_cover_width\)\.toBe\(640\)/u);
  assert.match(beforeWatcher, /expect\(neutralBaselineAlbum\.local_cover_height\)\.toBe\(640\)/u);
  assert.match(
    beforeWatcher,
    /expect\(USER_COVER_LINKED_FIELDS\.every\(\(field\) => neutralBaselineAlbum\[field\] !== null\)\)\.toBe\(true\)/u,
  );
  assert.match(beforeWatcher, /trackModalActions\.waitForCoverLookupImprovementIndicator\(false\)/u);

  const afterWatcher = scenario.slice(watcherBoundary);
  assert.doesNotMatch(
    afterWatcher,
    /waitForAutomaticProviderSearch\(\s*USER_OWNED_IMPROVEMENT_TARGET/u,
    'the existing album is never searched',
  );
  assert.match(afterWatcher, /expect\(searchedExisting\)\.toEqual\(\[\]\)/u);
  assert.match(
    afterWatcher,
    /selectAlbumDetailsByIdentityAndReadPayload\(\s*USER_OWNED_IMPROVEMENT_TARGET,?\s*\)/u,
  );
  assert.match(afterWatcher, /neutralPreservedAlbum\s*=\s*opened\.album/u);
  assert.match(
    afterWatcher,
    /expect\(neutralPreservedAlbum\.cover_selection_origin\)\.toBe\(neutralBaselineAlbum\.cover_selection_origin\)/u,
  );
  assert.match(
    afterWatcher,
    /expect\(neutralPreservedAlbum\.cover_ref\)\.toBe\(neutralBaselineAlbum\.cover_ref\)/u,
  );
  assert.match(
    afterWatcher,
    /expect\(neutralPreservedAlbum\.cover_revision\)\.toBe\(neutralBaselineAlbum\.cover_revision\)/u,
  );
  assert.match(
    afterWatcher,
    /for \(const field of USER_COVER_LINKED_FIELDS\) \{\s*expect\(neutralPreservedAlbum\[field\]\)\.toBe\(neutralBaselineAlbum\[field\]\);\s*\}/u,
  );
  assert.match(afterWatcher, /trackModalActions\.waitForCoverLookupImprovementIndicator\(false\)/u);
  assert.match(
    coverLookupActions,
    /naturalHeight:\s*element instanceof HTMLImageElement \? element\.naturalHeight : 0/u,
    'Displayed-image evidence must capture the browser-decoded natural height.',
  );
  assert.match(
    coverLookupActions,
    /naturalHeight:\s*displayedState\.naturalHeight/u,
    'Displayed-image evidence must return the browser-decoded natural height.',
  );
  assert.match(
    afterWatcher,
    /expect\(await coverLookupActions\.readProviderFixtureEvidence\(\)\)\.toEqual\(evidence\)/u,
    'Opening the existing album must not issue a provider search.',
  );
});

test('FTC-COVERS-019 captures the user-cover baseline before its first automatic scan', () => {
  const spec = read('tests/e2e/specs/coverLookup.spec.js');
  const title = 'FTC-COVERS-019 automatic improvement preserves a user-owned cover and clears after gallery open';
  const scenarioStart = spec.indexOf(`test('${title}',`);
  assert.ok(scenarioStart >= 0, `Expected exact scenario title: ${title}`);
  const scenarioEnd = spec.indexOf("\ntest('", scenarioStart + 1);
  const scenario = spec.slice(scenarioStart, scenarioEnd < 0 ? undefined : scenarioEnd);
  const firstScan = scenario.indexOf('triggerIncrementalScanAndWait()');
  assert.ok(firstScan >= 0, 'Expected FTC-COVERS-019 to run an automatic scan.');
  const baseline = scenario.slice(0, firstScan);

  assert.match(baseline, /expect\(baselineAlbum\.cover_selection_origin\)\.toBe\('user'\)/u);
  assert.match(baseline, /expect\(baselineAlbum\.local_cover_width\)\.toBe\(640\)/u);
  assert.match(baseline, /expect\(baselineAlbum\.local_cover_height\)\.toBe\(640\)/u);
  assert.match(
    baseline,
    /expect\(USER_COVER_LINKED_FIELDS\.every\(\(field\)\s*=>\s*baselineAlbum\[field\]\s*==\s*null\)\)\.toBe\(true\)/u,
  );
  assert.match(
    baseline,
    /trackModalActions\.waitForCoverLookupImprovementIndicator\(false\)/u,
  );
});

test('cover lookup cancellation evidence accepts one pre-cancel retry but rejects archive work or a third request', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/coverLookupProviderHelpers.js'),
  ).href;
  const { isCoverLookupCancellationSettledBeforeArchiveWork } = await import(moduleUrl);
  const evidence = {
    musicbrainz_started: 1,
    musicbrainz_completed: 0,
    cover_art_archive_requests: 0,
    later_provider_released: true,
  };

  assert.equal(isCoverLookupCancellationSettledBeforeArchiveWork(evidence), true);
  assert.equal(isCoverLookupCancellationSettledBeforeArchiveWork({
    ...evidence,
    musicbrainz_started: 2,
    musicbrainz_completed: 0,
  }), true);
  assert.equal(isCoverLookupCancellationSettledBeforeArchiveWork({
    ...evidence,
    musicbrainz_started: 2,
    musicbrainz_completed: 2,
  }), true);
  assert.equal(isCoverLookupCancellationSettledBeforeArchiveWork({
    ...evidence,
    musicbrainz_started: 3,
  }), false);
  assert.equal(isCoverLookupCancellationSettledBeforeArchiveWork({
    ...evidence,
    cover_art_archive_requests: 1,
  }), false);
});

test('cover lookup action explicitly sets and resets fixture Apple search latency', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js'),
  ).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({
      url: String(url),
      method: options?.method,
      body: JSON.parse(String(options?.body || '{}')),
    });
    return {
      ok: true,
      status: 200,
      async json() {
        return {
          itunes_search_delay_seconds: requests.at(-1).body.delay_seconds,
        };
      },
    };
  };

  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({
    page,
    testInfo: {
      config: {
        metadata: { providerBaseURL: 'http://127.0.0.1:4175' },
      },
    },
  });

  try {
    await actions.setProviderFixtureLatency(0.1);
    await actions.resetProviderFixture();
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.deepEqual(requests, [
    {
      url: 'http://127.0.0.1:4175/cover-lookup-fixture/control',
      method: 'POST',
      body: { action: 'set-itunes-search-delay', delay_seconds: 0.1 },
    },
    {
      url: 'http://127.0.0.1:4175/cover-lookup-fixture/control',
      method: 'POST',
      body: { action: 'set-mode', mode: 'no-results' },
    },
    {
      url: 'http://127.0.0.1:4175/cover-lookup-fixture/control',
      method: 'POST',
      body: { action: 'set-itunes-search-delay', delay_seconds: 0 },
    },
  ]);
});

test('shared fixtures guard request interception without blocking passive observation', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/support/requestInterceptionGuard.js'),
  ).href;
  const { BLOCKED_INTERCEPTION_METHODS, installRequestInterceptionGuard } = await import(moduleUrl);
  const observations = [];
  const target = {
    on(eventName) { observations.push(eventName); },
  };
  for (const methodName of BLOCKED_INTERCEPTION_METHODS) {
    target[methodName] = (...args) => `original:${methodName}:${args.join(',')}`;
  }
  const restore = installRequestInterceptionGuard(target, 'page');
  const dynamicMethod = 'route';
  const { route: destructuredRoute } = target;

  assert.throws(() => target[dynamicMethod]('**/*', () => {}), /production-parity violation/);
  assert.throws(() => destructuredRoute('**/*', () => {}), /production-parity violation/);
  for (const methodName of BLOCKED_INTERCEPTION_METHODS) {
    assert.throws(
      () => target[methodName]('argument'),
      new RegExp(`production-parity violation: page\\.${methodName}`),
    );
  }
  target.on('request');
  target.on('response');
  assert.deepEqual(observations, ['request', 'response']);

  restore();
  for (const methodName of BLOCKED_INTERCEPTION_METHODS) {
    assert.equal(target[methodName]('argument'), `original:${methodName}:argument`);
  }
});

test('context guard covers existing pages and future popups, then restores every patch', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/support/requestInterceptionGuard.js'),
  ).href;
  const { installContextRequestInterceptionGuard } = await import(moduleUrl);
  const createPage = () => ({
    route() { return 'original-page-route'; },
    routeFromHAR() { return 'original-page-har'; },
  });
  const existingPage = createPage();
  const popup = createPage();
  const context = new EventEmitter();
  context.pages = () => [existingPage];
  context.route = () => 'original-context-route';
  context.routeFromHAR = () => 'original-context-har';
  const observedPopups = [];
  let popupWasGuardedBeforeExistingListener = false;
  context.on('page', (page) => {
    observedPopups.push(page);
    assert.throws(
      () => page.route('/listener-api', () => {}),
      /production-parity violation/,
    );
    popupWasGuardedBeforeExistingListener = true;
  });

  const listenerCountBeforeGuard = context.listenerCount('page');
  const restore = installContextRequestInterceptionGuard(context);
  assert.throws(() => existingPage.route('/api', () => {}), /production-parity violation/);
  assert.throws(() => context.route('/api', () => {}), /production-parity violation/);

  context.emit('page', popup);
  assert.deepEqual(observedPopups, [popup], 'popup observation must remain available to tests');
  assert.equal(popupWasGuardedBeforeExistingListener, true);
  assert.throws(() => popup.route('/api', () => {}), /production-parity violation/);

  restore();
  restore();
  assert.equal(context.listenerCount('page'), listenerCountBeforeGuard);
  assert.equal(existingPage.route(), 'original-page-route');
  assert.equal(popup.route(), 'original-page-route');
  assert.equal(context.route(), 'original-context-route');
});

test('authenticated fixture state keeps account layout ownership while anonymous browser baselines stay explicit', async (t) => {
  const { withArtistTreePreference } = await import('../e2e/support/artistTreeStorageState.js');
  const source = read('tests/e2e/support/baseFixtures.js');
  assert.match(source, /initialArtistTreeFolded: \[null, \{ option: true \}\]/);
  const start = source.indexOf('  storageState: async');
  const end = source.indexOf('\n  managedAppLifecycle:', start);
  assert.ok(start >= 0 && end > start);
  const fixture = require('node:vm').runInNewContext(
    `({${source.slice(start, end)}}).storageState`, { withArtistTreePreference },
  );
  for (const reuseAuthentication of [true, false]) {
    for (const initialArtistTreeFolded of [null, false, true]) {
      await t.test(`${reuseAuthentication ? 'account' : 'anonymous'} / ${initialArtistTreeFolded}`, async () => {
        const authentication = { cookies: [{ name: 'owner', value: 'fixture' }], origins: [] };
        const before = structuredClone(authentication);
        let loginReads = 0;
        let useCalls = 0;
        await fixture({
          reuseAuthentication,
          initialArtistTreeFolded,
          baseURL: 'http://localhost:5000/?surface=albums',
          workerAuthentication: {
            async getStorageState() { loginReads += 1; return structuredClone(authentication); },
          },
        }, async (state) => {
          useCalls += 1;
          const expected = reuseAuthentication ? before : {
            cookies: [],
            origins: initialArtistTreeFolded === null ? [] : [{
              origin: 'http://localhost:5000',
              localStorage: [{
                name: 'albumhaven.shellLayoutPreferences.v1',
                value: JSON.stringify({ artistTreeFolded: initialArtistTreeFolded }),
              }],
            }],
          };
          assert.deepEqual(JSON.parse(JSON.stringify(state)), expected);
        });
        assert.equal(loginReads, reuseAuthentication ? 1 : 0);
        assert.equal(useCalls, 1);
        assert.deepEqual(authentication, before);
      });
    }
  }
});

test('fresh browser sessions retain independent ownership and clean up every context', async (t) => {
  const { withArtistTreePreference } = await import('../e2e/support/artistTreeStorageState.js');
  const source = read('tests/e2e/support/baseFixtures.js');
  const start = source.indexOf('  freshBrowserSession: async');
  const end = source.indexOf('\n  startupRelationProjectionReadiness:', start);
  const fixtureSource = source.slice(start, end);
  for (const failure of [null, 'initialize', 'dispose', 'artifact']) {
    await t.test(failure || 'normal teardown', async () => {
      const sessions = [];
      const attachments = [];
      const dependencyNames = [
        'GalleryActions', 'GalleryPage', 'ArtistPageSettingsActions', 'ArtistPageSettings',
        'CoverLookupActions', 'CoverLookup',
        'SearchToolbarActions', 'SearchToolbar', 'TagEditorActions', 'TagEditor',
        'TrackModalActions', 'TrackModal',
      ];
      const dependencies = Object.fromEntries(dependencyNames.map((name) => [name, class {}]));
      Object.assign(dependencies, {
        URL,
        withArtistTreePreference,
        installContextRequestInterceptionGuard: (context) => {
          context.guarded = true;
          return () => { context.restored = true; };
        },
        getProductionViewObserver: (page) => ({
          async initialize() {
            if (failure === 'initialize' && page.context.id === 2) throw new Error('initialize failed');
          },
          async dispose() {
            page.context.disposed = true;
            if (failure === 'dispose' && page.context.id === 1) throw new Error('dispose failed');
          },
        }),
        observePageRuntimeLogs: (page) => ({
          stop() { page.context.stopped = true; },
          snapshot() { return []; },
          stateChanges() { return []; },
        }),
        didTestFail: () => true,
        formatRuntimeLogs: () => 'logs',
        formatStateChanges: () => 'requests',
        queueLongTasks: async (collector, _observer, name) => collector.queueTextAttachment(name),
      });
      const fixture = require('node:vm').runInNewContext(
        `({${fixtureSource}}).freshBrowserSession`, dependencies,
      );
      const execution = fixture({
        browser: {
          async newContext(options) {
            const context = {
              id: sessions.length + 1, options,
              async newPage() {
                assert.equal(this.guarded, true);
                return { context: this, screenshot: async () => Buffer.from('screenshot') };
              },
              async close() { this.closed = true; },
            };
            sessions.push(context);
            return context;
          },
        },
        testArtifacts: {
          queueTextAttachment(name) {
            attachments.push(name);
            if (failure === 'artifact') throw new Error('artifact failed');
          },
          queueAttachment({ name }) { attachments.push(name); },
        },
        authenticateFreshBrowserSession: false,
        initialArtistTreeFolded: false,
        storageState: { cookies: [{ name: 'owner' }], origins: [] },
      }, async (factory) => {
        const first = await factory.create();
        const second = await factory.create();
        assert.notEqual(first.context, second.context);
        assert.notEqual(first.page, second.page);
        assert.equal(first.context.closed, undefined, 'first identity remains usable');
        for (const session of sessions) {
          assert.equal(session.options.storageState.cookies.length, 0);
          assert.deepEqual(session.options.storageState.origins, [{
            origin: 'http://localhost:5000',
            localStorage: [{ name: 'albumhaven.shellLayoutPreferences.v1', value: '{"artistTreeFolded":false}' }],
          }]);
        }
      }, { project: { use: { baseURL: 'http://localhost:5000' } } });
      if (failure) await assert.rejects(execution, /initialize failed|Failed to clean up fresh browser sessions/);
      else await execution;
      assert.equal(sessions.length, 2);
      for (const session of sessions) {
        assert.equal(session.disposed, true);
        assert.equal(session.restored, true);
        assert.equal(session.closed, true);
        if (failure !== 'initialize' || session.id !== 2) assert.equal(session.stopped, true);
      }
      if (!failure) {
        assert.equal(new Set(attachments).size, 8, 'each session retains its own failure evidence');
        assert.ok(attachments.includes('fresh-browser-session-long-tasks.txt'));
        assert.ok(attachments.includes('fresh-browser-session-2-long-tasks.txt'));
        assert.ok(attachments.includes('fresh-browser-session-runtime-log.txt'));
        assert.ok(attachments.includes('fresh-browser-session-2-runtime-log.txt'));
        assert.ok(attachments.includes('fresh-browser-session-requests.txt'));
        assert.ok(attachments.includes('fresh-browser-session-2-requests.txt'));
      }
    });
  }
});

test('all E2E specs inherit guarded fixtures and cannot create direct browser pages', () => {
  const e2eRoot = path.join(repoRoot, 'tests/e2e');
  const sources = [];
  const visit = (directory) => {
    for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
      const entryPath = path.join(directory, entry.name);
      if (entry.isDirectory()) visit(entryPath);
      else if (entry.name.endsWith('.js')) sources.push([entryPath, fs.readFileSync(entryPath, 'utf8')]);
    }
  };
  visit(e2eRoot);

  const directBrowserCreation = /\bbrowser\.newPage\s*\(|\bcontext\.newPage\s*\(|\.newContext\s*\(/;
  const baseFixturesPath = path.join(e2eRoot, 'support', 'baseFixtures.js');
  const mobileFixturesPath = path.join(e2eRoot, 'support', 'mobileFixtures.js');
  const guardedRoots = new Set([baseFixturesPath, mobileFixturesPath]);
  const inheritsGuardedTest = (filePath, seen = new Set()) => {
    if (guardedRoots.has(filePath)) return true;
    if (seen.has(filePath) || !fs.existsSync(filePath)) return false;
    seen.add(filePath);
    const source = fs.readFileSync(filePath, 'utf8');
    const imports = [...source.matchAll(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g)];
    return imports.some(([, names, specifier]) => {
      const importedTest = names.split(',').map(name => /^\s*test(?:\s+as\s+(\w+))?\s*$/.exec(name)).find(Boolean);
      if (!importedTest || !specifier.startsWith('.')) return false;
      const localTestName = importedTest[1] || 'test';
      const isSpec = filePath.endsWith('.spec.js');
      const extension = new RegExp(`${isSpec ? '(?:export\\s+)?' : 'export\\s+'}const\\s+test\\s*=\\s*${localTestName}\\.extend\\s*\\(`);
      const usesImportedTest = (isSpec && localTestName === 'test') || extension.test(source);
      return usesImportedTest
        && inheritsGuardedTest(path.resolve(path.dirname(filePath), specifier), new Set(seen));
    });
  };
  for (const [filePath, source] of sources) {
    assert.doesNotMatch(source, /\b(?:chromium|firefox|webkit)\.launch\s*\(/, filePath);
    if (filePath === baseFixturesPath) {
      const fixtureStart = source.indexOf('  freshBrowserSession: async');
      const fixtureEnd = source.indexOf('\n  startupRelationProjectionReadiness:', fixtureStart);
      assert.notEqual(fixtureStart, -1, 'freshBrowserSession fixture must remain explicitly named');
      assert.notEqual(fixtureEnd, -1, 'freshBrowserSession fixture must remain independently bounded');
      const freshBrowserSessionFixture = source.slice(fixtureStart, fixtureEnd);
      assert.match(
        freshBrowserSessionFixture,
        /freshBrowserSession: async \(\{\s*browser,\s*testArtifacts,\s*authenticateFreshBrowserSession,\s*storageState,\s*initialArtistTreeFolded,\s*longTaskEvidence,\s*readsCoverBytes,\s*\}, use, testInfo\)[\s\S]*browser\.newContext\([\s\S]*storageState: authenticateFreshBrowserSession \? storageState : withArtistTreePreference\(\s*\{ cookies: \[\], origins: \[\] \}, configuredBaseUrl, initialArtistTreeFolded,\s*\)[\s\S]*installContextRequestInterceptionGuard\(context\)[\s\S]*context\.newPage\(\)[\s\S]*new GalleryActions\(new GalleryPage\(page, testInfo\)\)[\s\S]*new ArtistPageSettingsActions\(new ArtistPageSettings\(page, testInfo\)\)[\s\S]*new CoverLookupActions\(new CoverLookup\(page, testInfo\), \{ readsCoverBytes \}\)[\s\S]*new TrackModalActions\(new TrackModal\(page, testInfo\)\)[\s\S]*restoreInterceptionGuard\(\)[\s\S]*context\.close\(\)[\s\S]*session\.restoreInterceptionGuard\(\)[\s\S]*session\.context\.close\(\)/,
      );
      assert.equal(
        (freshBrowserSessionFixture.match(/\.newContext\s*\(/g) || []).length,
        1,
        'freshBrowserSession owns exactly one context creation',
      );
      assert.equal(
        (freshBrowserSessionFixture.match(/\bcontext\.newPage\s*\(/g) || []).length,
        1,
        'freshBrowserSession owns exactly one page creation',
      );
      const sourceOutsideFreshBrowserSession = source.slice(0, fixtureStart) + source.slice(fixtureEnd);
      assert.doesNotMatch(sourceOutsideFreshBrowserSession, directBrowserCreation, filePath);
    } else if (filePath === mobileFixturesPath) {
      const factoryStart = source.indexOf('export function createMobileBrowserSessions(');
      const factoryEnd = source.indexOf('export const test = base.extend(', factoryStart);
      assert.ok(factoryStart >= 0 && factoryEnd > factoryStart, 'mobile session ownership must remain bounded');
      const factory = source.slice(factoryStart, factoryEnd);
      assert.equal((factory.match(/\.newContext\s*\(/g) || []).length, 1);
      assert.equal((factory.match(/\.newPage\s*\(/g) || []).length, 2);
      assert.match(factory, /installContextRequestInterceptionGuard\(freshContext\)/);
      assert.match(factory, /Promise\.allSettled\(entries\.map\(closeEntry\)\)/);
      assert.match(factory, /AggregateError/);
      const fixtures = source.slice(factoryEnd);
      assert.match(fixtures, /requestInterceptionGuard:[\s\S]*installContextRequestInterceptionGuard\(context\)[\s\S]*auto: true/);
      assert.match(fixtures, /mobileBrowserSessions: async \(\{ browser, context, requestInterceptionGuard \}/);
      assert.match(fixtures, /finally \{ await sessions\.closeAll\(\); \}/);
      assert.doesNotMatch(source.slice(0, factoryStart) + fixtures, directBrowserCreation, filePath);
    } else {
      assert.doesNotMatch(source, directBrowserCreation, filePath);
    }
    if (!filePath.endsWith('.spec.js')) continue;
    assert.equal(inheritsGuardedTest(filePath), true, `${filePath} must inherit a guarded named test fixture`);
    assert.doesNotMatch(source, /from ['"]@playwright\/test['"]/, filePath);
  }

  const baseFixtures = read('tests/e2e/support/baseFixtures.js');
  const coverLookupSpec = read('tests/e2e/specs/coverLookup.spec.js');
  assert.match(
    coverLookupSpec,
    /FTC-COVERS-011 selected local art remains authoritative after rescan and app restart[\s\S]*freshBrowserSession[\s\S]*managedAppLifecycle\.restart\(\)[\s\S]*freshBrowserSession\.create\(\)/,
  );
  const performanceFixtures = read('tests/e2e/support/performanceFixtures.js');
  assert.match(baseFixtures, /requestInterceptionGuard:[\s\S]*?\{ auto: true \}/);
  assert.match(performanceFixtures, /test as base[\s\S]*?base\.extend\s*\(/);
  assert.match(performanceFixtures, /GRACE USED — above 1000 ms target; within 1200 ms hard ceiling/);
  assert.match(performanceFixtures, /TARGET MET — at or below 1000 ms; 1200 ms hard ceiling/);
  const focusedProblematicSpec = read('tests/e2e/utilityProblematicFiles/utilityProblematicFiles.spec.js');
  const timingBudgetHelper = read('tests/e2e/helpers/timingBudget.js');
  assert.match(focusedProblematicSpec, /problematic-files-focused-readiness-contract/);
  assert.match(focusedProblematicSpec, /evaluateTimingBudget\(/);
  assert.match(focusedProblematicSpec, /expectTimingBudgetOutcome\(/);
  assert.match(focusedProblematicSpec, /formatTimingBudgetOutcome\(/);
  assert.match(timingBudgetHelper, /GRACE USED:/);
  assert.match(timingBudgetHelper, /TARGET MET:/);
  assert.match(timingBudgetHelper, /HARD FAIL:/);
});

test('gallery cover readiness requires decoded images or explicit final placeholders', () => {
  const gallery = read('tests/e2e/actions/galleryActions.js');

  assert.match(gallery, /coverImage\.complete\s*&&\s*coverImage\.naturalWidth\s*>\s*0/);
  assert.match(gallery, /url\.origin\s*===\s*window\.location\.origin/);
  assert.match(gallery, /url\.pathname\.startsWith\('\/cover\/'\)/);
  assert.match(gallery, /options\.allowPlaceholder\s*===\s*true/);
  assert.match(gallery, /allowPlaceholder requires a named placeholderScenario/);
  assert.match(gallery, /cover-placeholder-deferred/);
  assert.doesNotMatch(gallery, /allowPendingRemoteFallback/);
  assert.doesNotMatch(gallery, /remoteCoverTried/);
});

test('gallery readiness uses hydration state instead of a fixed virtualized-card count', () => {
  const gallery = read('tests/e2e/actions/galleryActions.js');
  const readinessStart = gallery.indexOf('async waitForGalleryReady');
  const readinessEnd = gallery.indexOf('async expectCentralLoaderHidden');
  assert.ok(readinessStart >= 0 && readinessEnd > readinessStart);
  const readiness = gallery.slice(readinessStart, readinessEnd);

  assert.match(gallery, /options\.minimumCards === undefined\s*\? 1/);
  assert.match(gallery, /metrics\.initialRefreshCompleted/);
  assert.match(gallery, /metrics\.marks\?\.initial_refresh_complete/);
  assert.match(gallery, /libraryLoader\.hidden/);
  assert.match(readiness, /startupProgress\.hidden/);
  assert.match(readiness, /startupProgressSelector: this\.galleryPage\.startupProgressSelector/);
  assert.match(gallery, /visibleCards\.length >= selectors\.minimumCards/);
  assert.match(gallery, /bounds\.width > 0 && bounds\.height > 0/);
  assert.doesNotMatch(readiness, /albumCards\.first\(\)/);
  assert.doesNotMatch(gallery, /minimumCards \?\? 10/);
});

test('album identity topology uses action-owned scrolling and rendered card locators only', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const expected = [
    { album: 'Sparse Album Edit Fixture', year: '2000' },
    { album: 'Sparse Album Edit Result', year: '2000' },
    { album: 'Sparse Year Edit Fixture', year: '2004' },
    { album: 'Sparse Year Edit Fixture', year: '2014' },
  ];
  const scrolls = [];
  const resets = [];
  let modeledScrollTop = 9134;
  let generationReadCount = 0;
  let renderedWindowReadCount = 0;
  const galleryPage = {
    readViewGenerationState(artistName) {
      assert.equal(artistName, 'E2E Rarity Artist');
      generationReadCount += 1;
      return { revision: renderedWindowReadCount < expected.length ? 1 : 2, settled: true };
    },
    async readRenderedAlbumIdentities(artistName, expectedAlbumNames) {
      assert.equal(artistName, 'E2E Rarity Artist');
      assert.deepEqual(expectedAlbumNames, [
        'Sparse Album Edit Fixture',
        'Sparse Album Edit Result',
        'Sparse Year Edit Fixture',
      ]);
      const attempt = Math.floor(renderedWindowReadCount / expected.length);
      const windowIndex = renderedWindowReadCount % expected.length;
      renderedWindowReadCount += 1;
      if (attempt === 0) {
        return [{
          ...expected[windowIndex],
          key: `mixed-generation-${windowIndex}`,
        }];
      }
      return expected.map((identity, index) => ({
        ...identity,
        key: `rendered-card-${index}`,
      }));
    },
  };
  const actions = new GalleryActions(galleryPage);
  actions.readGalleryScrollState = async () => ({
    clientHeight: 720,
    maxScrollTop: 10000,
    scrollTop: modeledScrollTop,
  });
  actions.scrollToAlbumUnderHeading = async (artistName, albumName, options) => {
    const attempt = Math.floor(scrolls.length / expected.length);
    const windowIndex = scrolls.length % expected.length;
    if (attempt === 1 && windowIndex === 0) {
      assert.equal(
        modeledScrollTop,
        9134,
        'A stable-generation retry must restore the captured gallery position before traversing again.',
      );
    }
    scrolls.push({ artistName, albumName, options });
    modeledScrollTop = 10000;
  };
  actions.restoreGalleryScrollPosition = async (targetScrollTop) => {
    resets.push({ from: modeledScrollTop, to: targetScrollTop });
    modeledScrollTop = targetScrollTop;
  };

  const topology = await actions.waitForAlbumIdentityTopology(
    'E2E Rarity Artist',
    expected,
    { waitAtBoundary: true },
  );
  assert.deepEqual(topology.identities, expected);
  assert.equal(topology.scroll.scrollTop, 9134);
  assert.equal(generationReadCount, 4 + expected.length * 4);
  assert.equal(renderedWindowReadCount, expected.length * 2);
  assert.deepEqual(resets, [{ from: 10000, to: 9134 }]);
  for (const { options } of scrolls) assert.ok(options.timeout > 0 && options.timeout <= 30000);
  assert.deepEqual(scrolls.map(({ options: { timeout, ...options }, ...scroll }) => ({ ...scroll, options })), [expected, expected].flatMap((attempt) => (
    attempt.map((identity) => ({
      artistName: 'E2E Rarity Artist',
      albumName: identity.album,
      options: { waitAtBoundary: true, year: identity.year },
    }))
  )));

  const pom = read('tests/e2e/poms/galleryPage.js');
  const galleryActions = read('tests/e2e/actions/galleryActions.js');
  const sparseScenario = read('tests/e2e/helpers/sparseTagEditScenario.js');
  assert.doesNotMatch(pom, /virtualGrid\.sections/);
  assert.doesNotMatch(pom, /readAlbumIdentityTopology/);
  assert.doesNotMatch(galleryActions, /completeVirtualGrid/);
  assert.doesNotMatch(sparseScenario, /completeVirtualGrid/);
  assert.match(
    pom,
    /readRenderedAlbumIdentities[\s\S]*return matchingCards\.evaluateAll/,
  );
  assert.match(
    galleryActions,
    /waitForAlbumIdentityTopology[\s\S]*retryRequiresScrollReset[\s\S]*restoreGalleryScrollPosition\(scroll\.scrollTop[\s\S]*readViewGenerationState\(artistName\)[\s\S]*new Map\(\)[\s\S]*scrollToAlbumUnderHeading\(artistName, identity\.album,[\s\S]*year: identity\.year[\s\S]*readRenderedAlbumIdentities[\s\S]*generationBefore\.revision !== generationAfter\.revision/,
  );
  assert.match(
    galleryActions,
    /restoreGalleryScrollPosition[\s\S]*maxScrollActions[\s\S]*Math\.min\(target, scrollState\.maxScrollTop\)[\s\S]*scrollActions < maxScrollActions[\s\S]*scrollGalleryBy\(deltaY, \{ timeout:[\s\S]*waitForGalleryScrollMovement/,
  );
  const clampedResetActions = new GalleryActions({
    async waitForGalleryScrollMovement() {},
  });
  let clampedScrollTop = 0;
  const clampedWheelDeltas = [];
  clampedResetActions.readGalleryScrollState = async () => ({
    clientHeight: 720,
    maxScrollTop: 5000,
    scrollTop: clampedScrollTop,
  });
  clampedResetActions.scrollGalleryBy = async (deltaY) => {
    clampedWheelDeltas.push(deltaY);
    clampedScrollTop = Math.min(5000, clampedScrollTop + deltaY);
  };
  const clampedReset = await clampedResetActions.restoreGalleryScrollPosition(
    9134,
    { maxActions: 2, timeout: 100 },
  );
  assert.equal(clampedReset.scrollTop, 5000);
  assert.deepEqual(clampedWheelDeltas, [5000]);

  const boundedResetActions = new GalleryActions({
    async waitForGalleryScrollMovement() {},
  });
  let boundedScrollTop = 0;
  const boundedWheelDeltas = [];
  boundedResetActions.readGalleryScrollState = async () => ({
    clientHeight: 720,
    maxScrollTop: 5000,
    scrollTop: boundedScrollTop,
  });
  boundedResetActions.scrollGalleryBy = async (deltaY) => {
    boundedWheelDeltas.push(deltaY);
    boundedScrollTop += Math.sign(deltaY);
  };
  await assert.rejects(
    boundedResetActions.restoreGalleryScrollPosition(
      4000,
      { maxActions: 2, timeout: 100 },
    ),
    /with 2 of 2 production wheel actions/,
  );
  assert.equal(boundedWheelDeltas.length, 2);
});

test('GalleryPage delegates artist-section identity to AlbumCard', () => {
  const galleryPage = read('tests/e2e/poms/galleryPage.js');

  assert.match(
    galleryPage,
    /sectionByArtistHeading\(artistHeading\) \{[\s\S]*return this\.albumCard\.sectionByArtistHeading\(artistHeading\);/,
  );
});

test('album cover readiness polls one atomic shared-card image checkpoint', () => {
  const galleryActions = read('tests/e2e/actions/galleryActions.js');
  const albumCard = read('tests/e2e/poms/albumCard.js');
  const methodStart = galleryActions.indexOf('async waitForAlbumCoverReadyUnderHeading(');
  const methodEnd = galleryActions.indexOf('\n  async scrollToAlbumUnderHeading(', methodStart);
  const methodSource = galleryActions.slice(methodStart, methodEnd);

  assert.match(
    methodSource,
    /expect\.poll\([\s\S]*readCoverImageReadinessByArtistAndAlbum\(artistName, albumName\)[\s\S]*\.toBe\(true\)/,
  );
  assert.doesNotMatch(methodSource, /toHaveJSProperty|toHaveAttribute/);
  assert.doesNotMatch(methodSource, /querySelectorAll\(selectors\.artistSectionSelector\)/);
  const checkpointStart = albumCard.indexOf('async readCoverImageReadinessByArtistAndAlbum(');
  const checkpointEnd = albumCard.indexOf('\n  get singleArtistContextNameSelector(', checkpointStart);
  const checkpointSource = albumCard.slice(checkpointStart, checkpointEnd);
  assert.match(checkpointSource, /cardsByArtistAndAlbum\(artistName, albumName, \{ visible: true \}\)/);
  assert.match(checkpointSource, /evaluateAll\(/);
  assert.match(checkpointSource, /resolvedImages\.length !== 1/);
  assert.match(checkpointSource, /image\.complete\s*&&\s*image\.naturalWidth > 0/);
  assert.match(checkpointSource, /data-production-cover-src/);
  assert.match(checkpointSource, /data-cover-visual-state/);
  assert.match(checkpointSource, /visualState\s*===\s*'ready'/);
  assert.match(checkpointSource, /sourceCoherent/);
  assert.match(checkpointSource, /currentSrc/);
  assert.match(checkpointSource, /renderedSrc/);
});

test('complete search expected card comes from the exact response payload', async () => {
  const { resolveSearchExpectedCard } = await import(pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/galleryActions.js'),
  ).href);

  assert.deepEqual(resolveSearchExpectedCard({
    query: 'Neal Morse',
    payload_tier: 'full',
    primary_artist_groups: [{
      artist: 'Neal Morse',
      albums: [{ name: 'Sola Scriptura' }],
    }],
  }, 'Neal Morse'), {
    album: 'Sola Scriptura',
    artist: 'Neal Morse',
  });
  assert.throws(
    () => resolveSearchExpectedCard({ query: 'Other', artist_groups: [] }, 'Neal Morse'),
    /exact full payload/i,
  );
});

test('mounted topology allows only the edited-card-sized trailing virtual boundary change', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/galleryActions.js'),
  ).href;
  const { evaluateMountedAlbumWindowTransition } = await import(moduleUrl);
  const card = (album, nodeId) => ({
    album,
    key: album.toLowerCase(),
    nodeId,
    year: '2000',
  });
  const initialCards = [
    card('Before', 1),
    card('Source', 2),
    card('After A', 3),
    card('After B', 4),
  ];
  const legitimateInsertion = evaluateMountedAlbumWindowTransition({
    editedAlbumNames: new Set(['Source', 'Destination']),
    initialCards,
    settledCards: [
      card('Before', 1),
      card('Source', 2),
      card('Destination', 5),
      card('After A', 3),
    ],
  });
  assert.deepEqual(
    legitimateInsertion.sharedSettled,
    legitimateInsertion.sharedInitial,
  );
  assert.equal(legitimateInsertion.removedAtSuffix, true);
  assert.equal(legitimateInsertion.addedAtSuffix, true);
  assert.equal(legitimateInsertion.boundaryChangeCount, 1);
  assert.equal(legitimateInsertion.boundaryChangeBudget, 1);

  const upwardJump = evaluateMountedAlbumWindowTransition({
    editedAlbumNames: new Set(['Source', 'Destination']),
    initialCards,
    settledCards: [
      card('Earlier A', 6),
      card('Earlier B', 7),
      card('Before', 1),
      card('Source', 2),
      card('Destination', 5),
    ],
  });
  assert.equal(upwardJump.addedAtSuffix, false);
  assert.ok(upwardJump.boundaryChangeCount > upwardJump.boundaryChangeBudget);
});

test('tag moves protect transient topology where observable and settle every repeated move exactly', () => {
  const pom = read('tests/e2e/poms/galleryPage.js');
  const actions = read('tests/e2e/actions/galleryActions.js');
  const spec = read('tests/e2e/specs/albumTagRename.spec.js');
  const caseStart = spec.indexOf("test('FTC-TAGS-015");
  const caseSource = spec.slice(caseStart);
  const firstMoveStart = caseSource.indexOf(
    "stepLogger.step('Move the first track into the destination album'",
  );
  const secondMoveStart = caseSource.indexOf(
    "stepLogger.step('Move the second track into the same destination album'",
    firstMoveStart,
  );
  const firstMoveSource = caseSource.slice(firstMoveStart, secondMoveStart);

  assert.ok(caseStart >= 0);
  assert.match(
    pom,
    /cardNodeIds = new WeakMap[\s\S]*?observedCards = cards\.map[\s\S]*?data-gallery-card-key[\s\S]*?nodeId[\s\S]*?orderIndex[\s\S]*?rowTop[\s\S]*?albumTrackCountSelector/,
  );
  assert.match(
    pom,
    /sameTopology[\s\S]*?JSON\.stringify\(left\.cards\) === JSON\.stringify\(right\.cards\)/,
  );
  assert.match(
    pom,
    /exactMultiplicity[\s\S]*?exactTrackCounts[\s\S]*?exactAbsence/,
  );
  assert.match(
    actions,
    /expectStableAlbumTopologyTransitionDuring[\s\S]*?observation\.violations[\s\S]*?finalSample\.cards[\s\S]*?baseline\.cards/,
  );
  assert.match(
    actions,
    /evaluateMountedAlbumWindowTransition[\s\S]*?sharedSettled[\s\S]*?sharedInitial[\s\S]*?removedAtSuffix[\s\S]*?addedAtSuffix[\s\S]*?boundaryChangeCount[\s\S]*?boundaryChangeBudget/,
    'shared unrelated cards must retain DOM identity and only a bounded trailing virtualization change is permitted',
  );
  assert.equal(
    caseSource.match(/expectStableAlbumTopologyTransitionDuring\(/g)?.length,
    4,
    'the first move, overlapping second move, first restore, and final merge must each be continuously observed',
  );
  assert.match(
    caseSource,
    /Repeat the same destination move through the owner-reported fifth edit[\s\S]*?applyAndWaitForSavedFiles\(\)[\s\S]*?readAlbumCardSummaryByIdentity[\s\S]*?readAlbumCardSummaryByIdentity/,
    'edits 3-5 must wait for physical-save completion and then assert both exact persisted cards',
  );
  assert.match(caseSource, /trackCount: '17 tracks'[\s\S]*?trackCount: '1 track'/);
  assert.match(caseSource, /trackCount: '16 tracks'[\s\S]*?trackCount: '2 tracks'/);
  assert.match(
    caseSource,
    /trackCount: '18 tracks'[\s\S]*?absentIdentities:[\s\S]*?SPLIT_RENAMED_ALBUM/,
  );
  assert.match(
    caseSource,
    /Move the second track into the same destination album[\s\S]*?Verify effective source numbering and the incomplete-order diagnosis[\s\S]*?settingsModalAppBarActions\.openSettings\(\)[\s\S]*?utilityTabBarActions\.openTab\('problematic-files'\)[\s\S]*?utilityProblematicFilesActions\.search\(SPLIT_ORIGINAL_ALBUM\)[\s\S]*?utilityProblematicFilesActions\.selectAlbumByTitle\(SPLIT_ORIGINAL_ALBUM\)[\s\S]*?readSelectedDetailSummary\(\)[\s\S]*?expect\(\[\.\.\.new Set\(detail\.problemReasons\)\]\)\.toEqual\(\[\s*'Incomplete track order: Disc 1 missing 1, 2',\s*\]\)[\s\S]*?settingsModalAppBarActions\.closeSettings\(\)[\s\S]*?galleryActions\.goto\(ARTIST_VIEW_URL\)[\s\S]*?Repeat the same destination move through the owner-reported fifth edit/,
    'after move 2, the production E2E must verify the exact Problematic Files diagnosis before edits 3-5 continue',
  );
  assert.match(
    caseSource,
    /firstMovePersistenceGate = await holdStructuralSavePersistence\(\)[\s\S]*?stage === 'before-edit-response'[\s\S]*?releaseFirstMoveStartCheckpoint\(firstMoveStartState\)[\s\S]*?Move the second track into the same destination album[\s\S]*?firstMoveCompletionSettledBeforeSecondEditResponse = firstMoveCompletionSettled[\s\S]*?await firstMovePersistenceGate\.release\(\)[\s\S]*?await firstMoveCompletionPromise[\s\S]*?Expected edit 2 to claim and render before edit 1 reconciled/,
    'the persistence gate must hold edit 1 at its terminal POST while edit 2 claims and renders, then release both overlapping completions',
  );
  assert.ok(firstMoveStart >= 0 && secondMoveStart > firstMoveStart);
  assert.equal(
    firstMoveSource.match(/checkpoint\(stage, \{ arm: true \}\)/g)?.length,
    1,
    'edit 1 must stop using the topology observer after its before-response checkpoint',
  );
  assert.match(
    firstMoveSource,
    /let firstMoveStartState = null[\s\S]*?if \(stage === 'before-edit-response'\) \{[\s\S]*?firstMoveStartState = await checkpoint\(stage, \{ arm: true \}\)[\s\S]*?return firstMoveStartState;[\s\S]*?if \(!firstMoveStartState\)[\s\S]*?throw new Error[\s\S]*?return firstMoveStartState;/,
    'edit 1 must reuse its retained plain snapshot after the move-1 observer finishes',
  );
  assert.match(
    caseSource,
    /Move the second track into the same destination album[\s\S]*?ftc-tags-015-after-second-move-gallery\.png[\s\S]*?waitForExactAlbumDetails\(\{[\s\S]*?title:\s*albumDetailsTitle\(SPLIT_ORIGINAL_ALBUM\)[\s\S]*?trackTitles:\s*sourceTrackTitlesAfterSecondMove[\s\S]*?displayedTrackNumbers[\s\S]*?ftc-tags-015-after-second-move-source-details\.png[\s\S]*?openTagEditor\(\)[\s\S]*?trackFilenames\)\.toEqual\([\s\S]*?sourceFilenamesAfterSecondMove[\s\S]*?ftc-tags-015-after-second-move-source-editor\.png[\s\S]*?title:\s*albumDetailsTitle\(SPLIT_RENAMED_ALBUM\)[\s\S]*?trackTitles:\s*destinationTrackTitlesAfterSecondMove[\s\S]*?ftc-tags-015-after-second-move-destination-details\.png[\s\S]*?trackFilenames\)\.toEqual\([\s\S]*?destinationFilenamesAfterSecondMove[\s\S]*?ftc-tags-015-after-second-move-destination-editor\.png[\s\S]*?Verify effective source numbering and the incomplete-order diagnosis/,
    'before Problematic Files navigation, move 2 must prove exact source and numeric-suffix destination membership in Details and Edit Tags',
  );
  assert.match(
    caseSource,
    /const topologyObservations = \[\][\s\S]*?transition:\s*'move-1'[\s\S]*?transition:\s*'move-2-overlapping-saves'[\s\S]*?transition:\s*'restore-1'[\s\S]*?transition:\s*'restore-final-merge'[\s\S]*?testArtifacts\.queueJsonAttachment\(\s*'ftc-tags-015-topology-observations'[\s\S]*?topologyObservations/,
    'all four continuously observed topology transitions must remain fixture-owned machine-readable evidence',
  );
  assert.doesNotMatch(
    caseSource,
    /testInfo\.attach\(/,
    'FTC-TAGS-015 evidence must flow through the shared artifact fixture',
  );
  assert.match(
    caseSource,
    /ftc-tags-015-after-first-restore-gallery\.png/,
    'the first restore must retain labeled intermediate 14/4 gallery proof',
  );
  assert.match(
    caseSource,
    /Capture the verified stable gallery, details, and editors[\s\S]*?setViewportSize\(\{ width: 1280, height: 960 \}\)[\s\S]*?scrollToAlbumUnderHeading\([\s\S]*?SPLIT_ORIGINAL_ALBUM[\s\S]*?scrollToAlbumUnderHeading\([\s\S]*?SPLIT_RENAMED_ALBUM[\s\S]*?ftc-tags-015-stable-gallery\.png[\s\S]*?setViewportSize\(\{ width: 1280, height: 720 \}\)[\s\S]*?scrollToAlbumUnderHeading\([\s\S]*?SPLIT_RENAMED_ALBUM[\s\S]*?readAlbumIdentityCardCount\([\s\S]*?album: SPLIT_ORIGINAL_ALBUM[\s\S]*?readAlbumIdentityCardCount\([\s\S]*?album: SPLIT_RENAMED_ALBUM/,
    'the retained stable-gallery proof must expose the numeric-suffix albums, then remount both identities at the regression viewport before opening details',
  );
});

test('FTC-TAGS-008 failed-write cleanup reloads one exact two-track rarity card before later cases', () => {
  const spec = read('tests/e2e/specs/albumTagRename.spec.js');
  const caseStart = spec.indexOf("test('FTC-TAGS-008 keeps a failed file write readable");
  const caseEnd = spec.indexOf("test('FTC-TAGS-009", caseStart);
  const caseSource = spec.slice(caseStart, caseEnd);

  assert.ok(caseStart >= 0 && caseEnd > caseStart);
  assert.match(
    caseSource,
    /unwritableTrack\.restore\(\)[\s\S]*?readVisibleHistoryText\(\)[\s\S]*?settingsModalAppBarActions\.closeSettings\(\)[\s\S]*?changedId3Frames\(filesBefore, filesAfter\)[\s\S]*?Reload the unchanged rarity fixture as one exact two-track album[\s\S]*?trackModalActions\.closeIfOpen\(\)[\s\S]*?page\.reload\(\{ waitUntil: 'domcontentloaded' \}\)[\s\S]*?waitForGalleryReady\(\)[\s\S]*?readAlbumIdentityCardCount\(\{[\s\S]*?album:\s*FAILURE_FIXTURE_ALBUM[\s\S]*?year:\s*FIXTURE_YEAR[\s\S]*?\}\)\)\.toBe\(1\)[\s\S]*?waitForExactAlbumDetails\(\{[\s\S]*?trackTitles:\s*\['Apply Rarity Here', 'Remain Editable'\]/,
    'failed-write cleanup must restore the file, prove both files unchanged, and reload one card with its exact two tracks',
  );
});

test('terminal tag-save contracts keep one pending POST authoritative without status polling', () => {
  const actions = read('tests/e2e/actions/tagEditorActions.js');
  const renameSpec = read('tests/e2e/specs/albumTagRename.spec.js');
  const creditsSpec = read('tests/e2e/specs/albumTrackCredits.spec.js');
  const autoNumberSpec = read('tests/e2e/specs/tagEditorAutoNumber.spec.js');

  assert.match(
    actions,
    /applyAndWaitForTerminalSavedResponse[\s\S]*?timeout = options\.timeout \|\| 35000[\s\S]*?TAG_EDIT_RUNNING_MESSAGE[\s\S]*?expect\(postSettled\)\.toBe\(false\)[\s\S]*?whilePostInFlight[\s\S]*?save_task_status\)\.toBe\('completed'\)[\s\S]*?TAG_EDIT_SAVED_MESSAGE[\s\S]*?expect\(saveTaskPollCount\)\.toBe\(0\)/,
  );
  assert.match(
    actions,
    /terminalAlertDismissalTimeout[\s\S]*?save_task_status\)\.toBe\('completed'\)[\s\S]*?TAG_EDIT_SAVED_MESSAGE[\s\S]*?terminalAlertDismissalTimeout/,
  );
  assert.doesNotMatch(actions, /applyAndWaitForProductionPollWindowExhaustion/);
  assert.match(
    renameSpec,
    /applyAndWaitForTerminalSavedResponse\([\s\S]*?whilePostInFlight[\s\S]*?isPostSettled\(\)\)\.toBe\(false\)[\s\S]*?readAlbumIdentityCardCount[\s\S]*?waitForTitle[\s\S]*?isPostSettled\(\)\)\.toBe\(false\)[\s\S]*?persistenceGate\.release\(\)/,
  );
  assert.match(
    creditsSpec,
    /applyAndWaitForTerminalSavedResponse\([\s\S]*?whilePostInFlight[\s\S]*?isPostSettled\(\)\)\.toBe\(false\)[\s\S]*?readSplitCredits[\s\S]*?isPostSettled\(\)\)\.toBe\(false\)[\s\S]*?persistenceGate\.release\(\)/,
  );
  assert.match(
    autoNumberSpec,
    /applyAndWaitForSavedFiles\(\{\s*terminalAlertDismissalTimeout: 3500,\s*\}\)/,
  );

  const optimisticMethodStart = actions.indexOf('async applyAndObserveOptimisticState');
  const optimisticMethod = actions.slice(optimisticMethodStart);
  assert.ok(optimisticMethodStart >= 0);
  assert.match(optimisticMethod, /save_task_status\)\.toBe\('completed'\)/);
  assert.match(optimisticMethod, /TAG_EDIT_SAVED_MESSAGE/);
  assert.doesNotMatch(optimisticMethod, /saveTaskStatuses|\/utilities\/save-task\/|production poller/);
  assert.doesNotMatch(optimisticMethod, /Library view updated from saved files\./);
});

test('FTC-TAGS-008 keeps terminal failure actionable and opens the exact Log History detail', () => {
  const spec = read('tests/e2e/specs/albumTagRename.spec.js');
  const caseStart = spec.indexOf("test('FTC-TAGS-008 keeps a failed file write readable");
  const caseEnd = spec.indexOf("test('FTC-TAGS-009", caseStart);
  const caseSource = spec.slice(caseStart, caseEnd);

  assert.ok(caseStart >= 0 && caseEnd > caseStart);
  assert.match(caseSource, /utilityLogHistoryActions/);
  // The file write fails on the real media path (no interception): the page shows the owner's copy, and the
  // raw error stays in Log History with every path shown as "[path]" (Log History never shows a path).
  assert.doesNotMatch(caseSource, /page\.route\(|temporarilyRevokeRuntimeDeletePrivileges/);
  assert.match(caseSource, /temporarilyMakeGeneratedMp3Unavailable\(\{[\s\S]*?filename: FAILURE_FIXTURE_TRACK/);
  assert.match(caseSource, /applyAndWaitForFailure\(\{ expectedErrorPattern: \/\^Save failed: Read-only files\$\/u \}\)/);
  assert.match(caseSource, /expect\(failure\.payload\.failure_stage\)\.toBe\('media_write'\)/);
  assert.match(caseSource, /expect\(failure\.alertText\)\.not\.toContain\(FAILURE_FIXTURE_TRACK\)/);
  assert.match(
    caseSource,
    /openLogHistoryFromFailure\(\)[\s\S]*?utilityLogHistoryActions\.waitForReady\(\)[\s\S]*?const historyText = await utilityLogHistoryActions\.readVisibleHistoryText\(\);\s*expect\(historyText\)\.toContain\(redactedFailureError\)/,
  );
  assert.match(caseSource, /expect\(redactedFailureError\)\.toContain\('\[path\]'\)/);
  assert.match(caseSource, /unwritableTrack\.sourcePath,[\s\S]*?expect\(historyText\)\.not\.toContain\(realPath\)/);
  assert.doesNotMatch(caseSource, /\.toContain\(failureError\)/);
});

test('FTC-TAGS-020 completion observation uses the authoritative edit POST without save-task polling', () => {
  const actions = read('tests/e2e/actions/tagEditorActions.js');
  const methodStart = actions.indexOf('async applyAndReturnAcceptedEdit');
  const methodEnd = actions.indexOf('async applyAndWaitForTerminalSavedResponse', methodStart);
  const method = actions.slice(methodStart, methodEnd);

  assert.ok(methodStart >= 0 && methodEnd > methodStart);
  assert.match(method, /save_task_status\)\.toBe\('completed'\)/);
  assert.match(
    method,
    /const terminalSavedAlert = this\.tagEditor\.repairAlertMessage;[\s\S]*?waitForCompletion:\s*async\s*\([^)]*\)\s*=>\s*\{[\s\S]*?await expect\(terminalSavedAlert\)\.toHaveText\(\s*TAG_EDIT_SAVED_MESSAGE[\s\S]*?return payload;/,
    'completion must await the captured exact saved alert before returning the authoritative terminal POST payload',
  );
  assert.doesNotMatch(method, /saveTaskStatuses/);
  assert.doesNotMatch(method, /\/utilities\/save-task\//);
  assert.doesNotMatch(method, /production poller/);
  const confirmClickStartedAt = method.indexOf(
    'const confirmClickPromise = this.tagEditor.confirmButton.click();',
  );
  const beforeResponseStartedAt = method.indexOf(
    'options.onBeforeResponse({ confirmationClickedAt })',
  );
  const confirmClickAwaitedAt = method.indexOf('await confirmClickPromise;');
  const beforeResponseAwaitedAt = method.indexOf('await beforeResponsePromise;');
  assert.ok(confirmClickStartedAt >= 0, 'the real confirm click must start as a promise');
  assert.ok(
    beforeResponseStartedAt > confirmClickStartedAt,
    'the concurrent-interaction hook must start after the real confirm click is initiated',
  );
  assert.ok(
    confirmClickAwaitedAt > beforeResponseStartedAt,
    'the helper must not await the click before starting the concurrent-interaction hook',
  );
  assert.ok(
    beforeResponseAwaitedAt > confirmClickAwaitedAt,
    'the helper must await the concurrent-interaction hook before accepting the response',
  );
  assert.doesNotMatch(method, /\.route\(|\.unroute\(|route\.fetch\(|route\.fulfill\(/);
});

test('FTC-TAGS-020 restores scroll after its suffix-five diagnostic traversal', () => {
  const spec = read('tests/e2e/specs/ddtStudioRecordsRenderer.spec.js');
  const caseStart = spec.indexOf("test('FTC-TAGS-020");
  const caseSource = spec.slice(caseStart);

  assert.ok(caseStart >= 0);
  assert.match(
    caseSource,
    /if \(suffix === 5\) \{[\s\S]*?await settingsModalAppBarActions\.closeSettings\(\);[\s\S]*?await trackModalActions\.close\(\);[\s\S]*?await galleryActions\.restoreGalleryScrollPosition\(preEditScrollTop\);[\s\S]*?await openAlbumDetails\(SOURCE_ALBUM\);/,
    'the intentional suffix diagnostic must restore its own scroll side effect before the preservation checkpoint',
  );
});

test('functional race checks arm transient mutation observation before submit and compare reload from the immediate playback position', () => {
  const identitySpec = read('tests/e2e/specs/albumIdentityConsolidation.spec.js');
  const reloadSpec = read('tests/e2e/specs/playerReloadAutoplayAllowed.spec.js');
  const playerActions = read('tests/e2e/actions/globalPlayerActions.js');

  assert.match(
    identitySpec,
    /const pendingContinuityPromise = utilityProblematicFilesActions[\s\S]*?\.waitForMutationOverlayAndReadContinuity\(\);[\s\S]*?applyAndReturnAcceptedEdit\(\)[\s\S]*?await pendingContinuityPromise/,
  );
  assert.match(
    playerActions,
    /const preReload = await this\.globalPlayer\.readPlaybackTiming\(\);[\s\S]*?page\.reload[\s\S]*?preReload,/,
  );
  assert.match(
    reloadSpec,
    /pauseAndReadListenCheckpoint\(\)[\s\S]*?waitForFullTrackTiming\(\)[\s\S]*?reloadAndWaitForRestoredTrack\(/,
    'paused reload must await the listen checkpoint and claim release before reading its snapshot',
  );
  assert.match(
    reloadSpec,
    /restored\.initialRestore\.currentTime - restored\.preReload\.currentTime/,
  );
});

test('the first selected-track move proves exact numeric-suffix destination membership', () => {
  const spec = read('tests/e2e/specs/albumTagRename.spec.js');
  const caseStart = spec.indexOf("test('FTC-TAGS-009");
  const caseEnd = spec.indexOf("test('FTC-TAGS-015", caseStart);
  const caseSource = spec.slice(caseStart, caseEnd);

  assert.ok(caseStart >= 0);
  const proofStart = caseSource.indexOf(
    "stepLogger.step('Verify both covered albums and exact track counts in the current gallery'",
  );
  const proofEnd = caseSource.indexOf(
    "stepLogger.step('Move a second source track into a distinct destination album'",
    proofStart,
  );
  const proofSource = caseSource.slice(proofStart, proofEnd);

  assert.ok(proofStart >= 0 && proofEnd > proofStart);
  assert.match(
    proofSource,
    /waitForExactAlbumDetails\(\{[\s\S]*?title:\s*albumDetailsTitle\(SPLIT_RENAMED_ALBUM\)[\s\S]*?trackTitles:\s*\[EXPECTED_SPLIT_TRACK_TITLES\[0\]\][\s\S]*?displayedTrackNumbers:\s*\[1\]/,
    'the destination Details view must prove the exact moved title and displayed number',
  );
  assert.match(
    proofSource,
    /ftc-tags-009-first-move-destination-details\.png[\s\S]*?openTagEditor\(\)[\s\S]*?trackFilenames\)\.toEqual\(\s*\[SPLIT_SELECTED_FILENAME\][\s\S]*?ftc-tags-009-first-move-destination-editor\.png/,
    'the destination Edit Tags view must prove the exact moved filename and retain labeled proof',
  );
});

test('sparse optimistic POM observation atomically reads visible section count and rendered identities', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/poms/galleryPage.js'),
  ).href;
  const { parseArtistAlbumCount } = await import(moduleUrl);
  assert.equal(
    typeof parseArtistAlbumCount,
    'function',
    'Expected a visible artist-header count reader that does not depend on the mounted virtual window.',
  );
  assert.equal(parseArtistAlbumCount('14 albums'), 14);
  assert.equal(parseArtistAlbumCount('1 album'), 1);

  const pom = read('tests/e2e/poms/galleryPage.js');
  const observationMethod = pom.match(
    /async readProductionVisibleAlbumObservation[\s\S]*?\n  }/,
  )?.[0] || '';
  assert.match(
    observationMethod,
    /sectionByArtistHeading\(artistName\)[\s\S]*await section\.evaluate[\s\S]*\.family-artist-header > span:last-child[\s\S]*ownsSingleArtist[\s\S]*artistMetaText[\s\S]*renderedIdentities[\s\S]*albumCount:\s*parseArtistAlbumCount\(observation\.artistMetaText\)/,
  );
  assert.doesNotMatch(
    observationMethod,
    /readRenderedAlbumIdentities|productionViewObserver|virtualGrid|__ALBUM_HAVEN_VIRTUAL_GRID__/,
  );
});

test('sparse optimistic action rejects a missing adjacent identity without scrolling', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/galleryActions.js'),
  ).href;
  const { GalleryActions } = await import(moduleUrl);
  const observationCalls = [];
  const actions = new GalleryActions({
    async readProductionVisibleAlbumObservation(artistName, expectedAlbumNames) {
      observationCalls.push({ artistName, expectedAlbumNames });
      return {
        albumCount: 14,
        renderedIdentities: [
          { album: 'Sparse Year Edit Fixture', year: '2014' },
        ],
      };
    },
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 720,
    maxScrollTop: 10000,
    scrollTop: 9134,
  });
  actions.scrollToAlbumUnderHeading = async () => {
    assert.fail('A transient optimistic observation must not scroll the gallery.');
  };
  actions.scrollGalleryBy = async () => {
    assert.fail('A transient optimistic observation must not scroll the gallery.');
  };

  await assert.rejects(
    actions.readCurrentProductionVisibleAlbumObservation(
      'E2E Rarity Artist',
      [
        { album: 'Sparse Year Edit Fixture', year: '2004' },
        { album: 'Sparse Year Edit Fixture', year: '2014' },
      ],
      { expectedAlbumCount: 14 },
    ),
    /Expected every provided E2E Rarity Artist album identity to be rendered in the current optimistic window/,
  );
  assert.deepEqual(observationCalls, [{
    artistName: 'E2E Rarity Artist',
    expectedAlbumNames: ['Sparse Year Edit Fixture'],
  }]);
});

test('sparse optimistic action accepts exact adjacent identities and preserves count and scroll', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/galleryActions.js'),
  ).href;
  const { GalleryActions } = await import(moduleUrl);
  const actions = new GalleryActions({
    async readProductionVisibleAlbumObservation() {
      return {
        albumCount: 14,
        renderedIdentities: [
          { album: 'Sparse Year Edit Fixture', year: '2014' },
          { album: 'Sparse Year Edit Fixture', year: '2004' },
        ],
      };
    },
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 720,
    maxScrollTop: 10000,
    scrollTop: 9134,
  });
  actions.scrollToAlbumUnderHeading = async () => {
    assert.fail('An exact adjacent optimistic observation must not scroll the gallery.');
  };
  actions.scrollGalleryBy = async () => {
    assert.fail('An exact adjacent optimistic observation must not scroll the gallery.');
  };

  const observation = await actions.readCurrentProductionVisibleAlbumObservation(
    'E2E Rarity Artist',
    [
      { album: 'Sparse Year Edit Fixture', year: '2004' },
      { album: 'Sparse Year Edit Fixture', year: '2014' },
    ],
    { expectedAlbumCount: 14 },
  );

  assert.deepEqual(observation, {
    albumCount: 14,
    renderedIdentities: [
      { album: 'Sparse Year Edit Fixture', year: '2004' },
      { album: 'Sparse Year Edit Fixture', year: '2014' },
    ],
    scroll: {
      clientHeight: 720,
      maxScrollTop: 10000,
      scrollTop: 9134,
    },
  });

  const sparseScenario = read('tests/e2e/helpers/sparseTagEditScenario.js');
  const sparseSpec = read('tests/e2e/specs/sparseTagEditReconciliation.spec.js');
  const yearScenario = sparseSpec.slice(
    sparseSpec.indexOf("test('FTC-TAGS-013"),
  );
  const transientObservation = sparseScenario.match(
    /readOptimisticState: async \(stage\) => \{[\s\S]*?return \{ stage, \.\.\.topology \};\s*\}/,
  )?.[0] || '';
  assert.match(
    sparseScenario,
    /visibleAlbumCountBeforeEdit[\s\S]*readCurrentProductionVisibleAlbumObservation[\s\S]*resultIdentities\.length - 1/,
  );
  assert.match(
    sparseScenario,
    /await galleryActions\.selectAlbumDetailsByIdentity\(\{\s*artist:\s*FIXTURE_ARTIST,\s*\.\.\.originalIdentity,\s*\},\s*\{\s*waitAtBoundary:\s*true,\s*\}\);/,
    'The root startup preview must finish hydrating before the sparse fixture is declared absent.',
  );
  const initialTopologyIndex = sparseScenario.indexOf(
    'waitForAlbumIdentityTopology(\n      FIXTURE_ARTIST,\n      [originalIdentity],\n      { waitAtBoundary: true },',
  );
  const initialAlbumSelectionIndex = sparseScenario.indexOf(
    'selectAlbumDetailsByIdentity({\n      artist: FIXTURE_ARTIST,\n      ...originalIdentity,',
  );
  assert.ok(
    initialTopologyIndex >= 0 && initialTopologyIndex < initialAlbumSelectionIndex,
    'The sparse fixture topology must be observed before opening the modal hides its virtualized card.',
  );
  assert.match(
    sparseScenario,
    /visibleObservationBeforeEdit[\s\S]*readCurrentProductionVisibleAlbumObservation\(\s*FIXTURE_ARTIST,\s*\[\],\s*\)/,
    'The post-topology section-count read must not require the virtualized target card to remain mounted.',
  );
  assert.match(transientObservation, /readCurrentProductionVisibleAlbumObservation/);
  assert.doesNotMatch(
    transientObservation,
    /waitForAlbumIdentityTopology|scrollToAlbum|waitForGalleryScrollPosition/,
  );
  assert.match(
    yearScenario,
    /appBarActions[\s\S]*trackCount: 17[\s\S]*trackCount: 1[\s\S]*verifyAfterIncrementalScan: true/,
  );
  assert.match(
    sparseScenario,
    /if \(verifyAfterIncrementalScan\)[\s\S]*appBarActions\.triggerIncrementalScanAndWait\(\)[\s\S]*assertAlbumTopologyAndTrackCounts[\s\S]*freshBrowserSession\.create\(\)/,
  );
});

test('sparse tag response observation starts while the initial topology observation is still pending', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/tagEditorActions.js'),
  ).href;
  const { TagEditorActions } = await import(moduleUrl);
  const createDeferred = () => {
    let resolve;
    const promise = new Promise((resolvePromise) => {
      resolve = resolvePromise;
    });
    return { promise, resolve };
  };
  const editResponseDeferred = createDeferred();
  const initialObservationStarted = createDeferred();
  const releaseInitialObservation = createDeferred();
  const retainedObservationStarted = createDeferred();
  const observedStages = [];
  const request = {
    method: () => 'POST',
    postDataJSON: () => ({
      album: { key: 'sparse-source' },
      client_request_id: '6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f',
      confirmed: true,
      updates: {
        'D:\\Synthetic Music\\Rarity Artist\\Sparse Album\\01 Apply Rarity.mp3': {
          album: 'Sparse Album Edit Result',
        },
      },
    }),
    url: () => 'http://127.0.0.1:4173/utilities/edit-tags',
  };
  const editResponse = {
    json: async () => ({
      ok: true,
      save_task_id: 'sparse-save-task',
      save_task_status: 'completed',
      updated_albums: [],
    }),
    ok: () => true,
    request: () => request,
    status: () => 200,
    url: () => 'http://127.0.0.1:4173/utilities/edit-tags',
  };
  const completedResponse = {
    json: async () => ({
      ok: true,
      status: 'completed',
      updated_albums: [],
    }),
    request: () => ({ method: () => 'GET' }),
    url: () => 'http://127.0.0.1:4173/utilities/save-task/sparse-save-task',
  };
  const page = new EventEmitter();
  page.waitForRequest = async (predicate) => {
    assert.equal(predicate(request), true);
    return request;
  };
  page.waitForResponse = async (predicate) => {
    assert.equal(predicate(editResponse), true);
    return editResponseDeferred.promise;
  };
  const passingLocator = {
    _apiName: 'Locator',
    async _expect() {
      return { matches: true, received: { value: true }, log: [] };
    },
    toString() {
      return '<deterministic tag editor locator>';
    },
  };
  const actions = new TagEditorActions({
    applyButton: { async click() {} },
    confirmButton: {
      async click() {
        editResponseDeferred.resolve(editResponse);
      },
    },
    confirmDialog: passingLocator,
    confirmOverlay: passingLocator,
    overlay: passingLocator,
    page,
    repairAlertMessage: passingLocator,
  });
  const operation = actions.applyAndObserveOptimisticState({
    expectedField: 'album',
    expectedValue: 'Sparse Album Edit Result',
    expectedFilename: '01 Apply Rarity.mp3',
    readOptimisticState: async (stage) => {
      observedStages.push(stage);
      if (stage === 'before-edit-response') {
        initialObservationStarted.resolve();
        await releaseInitialObservation.promise;
      } else {
        retainedObservationStarted.resolve();
      }
      return { stage };
    },
  });

  let orderingFailure = null;
  await initialObservationStarted.promise;
  await new Promise((resolve) => setImmediate(resolve));
  try {
    assert.deepEqual(
      [...observedStages],
      [
        'before-edit-response',
        'after-terminal-response',
      ],
      'The response-stage observation must start from the edit response instead of waiting for the initial topology traversal.',
    );
  } catch (error) {
    orderingFailure = error;
  } finally {
    releaseInitialObservation.resolve();
    await retainedObservationStarted.promise;
    await new Promise((resolve) => setImmediate(resolve));
    page.emit('response', completedResponse);
    await operation;
  }
  if (orderingFailure) throw orderingFailure;
});

test('saved-file completion callback runs before post-completion UI assertions', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/tagEditorActions.js'),
  ).href;
  const { TagEditorActions } = await import(moduleUrl);
  const events = [];
  const request = {
    method: () => 'POST',
    url: () => 'http://127.0.0.1:4173/utilities/edit-tags',
  };
  const editPayload = {
    ok: true,
    save_task_id: 'completed-save-task',
    updated_albums: [],
  };
  const editResponse = {
    json: async () => editPayload,
    ok: () => true,
    request: () => request,
    status: () => 200,
    url: () => request.url(),
  };
  const completedTask = {
    ok: true,
    status: 'completed',
    updated_albums: [],
  };
  const completedResponse = {
    json: async () => completedTask,
    request: () => ({ method: () => 'GET' }),
    url: () => (
      'http://127.0.0.1:4173/utilities/save-task/completed-save-task'
    ),
  };
  const page = new EventEmitter();
  page.waitForResponse = async (predicate) => {
    assert.equal(predicate(editResponse), true);
    return editResponse;
  };
  const locator = (label) => ({
    _apiName: 'Locator',
    async _expect(expression) {
      events.push(`assert:${label}:${expression}`);
      return { matches: true, received: { value: true }, log: [] };
    },
    toString() {
      return `<${label}>`;
    },
  });
  const actions = new TagEditorActions({
    applyButton: { async click() {} },
    confirmButton: {
      async click() {
        page.emit('response', completedResponse);
      },
    },
    confirmDialog: locator('confirm-dialog'),
    confirmOverlay: locator('confirm-overlay'),
    overlay: locator('overlay'),
    page,
    repairAlert: locator('repair-alert'),
    repairAlertMessage: locator('repair-alert-message'),
  });

  await actions.applyAndWaitForSavedFiles({
    timeout: 1000,
    onSaveTaskCompleted(completion) {
      events.push('callback');
      assert.equal(completion.saveTaskId, 'completed-save-task');
      assert.equal(completion.task, completedTask);
      assert.equal(completion.editPayload, editPayload);
    },
  });

  const callbackIndex = events.indexOf('callback');
  const alertAssertionIndex = events.findIndex((event) => (
    event.startsWith('assert:repair-alert-message:')
  ));
  const overlayAssertionIndex = events.findIndex((event) => (
    event.startsWith('assert:overlay:')
  ));
  assert.ok(callbackIndex >= 0, 'The terminal save completion callback must run.');
  assert.ok(
    callbackIndex < alertAssertionIndex,
    'The terminal callback must run before the success-alert assertion.',
  );
  assert.ok(
    callbackIndex < overlayAssertionIndex,
    'The terminal callback must run before the overlay assertion.',
  );
});

test('terminal tag-edit failure waits for the failure notification before reading it', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/tagEditorActions.js'),
  ).href;
  const { TagEditorActions } = await import(moduleUrl);
  const events = [];
  let alertText = 'Updating 1 track in “Fixture Album”.';
  const passingLocator = {
    _apiName: 'Locator',
    async _expect() {
      return { matches: true, received: { value: true }, log: [] };
    },
    toString() {
      return '<deterministic tag editor locator>';
    },
  };
  const repairAlertMessage = {
    _apiName: 'Locator',
    async _expect(expression) {
      events.push(expression);
      if (expression === 'to.have.text') {
        alertText = 'permission denied table ignored_versions';
      }
      return { matches: true, received: { value: alertText }, log: [] };
    },
    async textContent() {
      return alertText;
    },
    toString() {
      return '<repair alert message>';
    },
  };
  const overlay = {
    ...passingLocator,
    async _expect(expression) {
      events.push(expression);
      return { matches: true, received: { value: true }, log: [] };
    },
  };
  const actions = new TagEditorActions({
    confirmOverlay: passingLocator,
    overlay,
    repairAlert: passingLocator,
    repairAlertMessage,
  });

  const result = await actions.readTerminalEditFailure({
    payload: {
      error: 'permission denied for table ignored_versions',
      save_task_id: 'failed-save-task',
      save_task_status: 'failed',
      failure_stage: 'persistence',
      edit_outcome: 'failed_rolled_back',
    },
    response: { status: () => 500 },
    timeout: 1000,
  });

  assert.ok(events.includes('to.be.hidden'));
  assert.ok(!events.includes('to.be.visible'));
  assert.ok(events.includes('to.have.text'));
  assert.equal(result.alertText, 'permission denied table ignored_versions');
});

test('tag-editor summary treats an absent transient repair alert as empty', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/tagEditorActions.js'),
  ).href;
  const { TagEditorActions } = await import(moduleUrl);
  const text = value => ({ textContent: async () => value });
  const actions = new TagEditorActions({
    subtitle: text('Edit tracks'),
    trackTitles: { allTextContents: async () => ['01 - Track.mp3'] },
    activeTrackButtons: { count: async () => 1 },
    exceptionSelect: { inputValue: async () => '' },
    customCollectionNameInput: { inputValue: async () => '' },
    repairAlertMessage: { allTextContents: async () => [] },
  });
  assert.deepEqual(await actions.readSummary(), {
    subtitle: 'Edit tracks',
    trackFilenames: ['01 - Track.mp3'],
    activeTrackCount: 1,
    exceptionType: '',
    customCollectionName: '',
    alertText: '',
  });
});

test('FTC-OPS-003C proves the enabled cover cancel action is rendered only while production cover work is active', async () => {
  const helperUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/helpers/scanPerformanceHelpers.js')).href;
  const { waitForStatusCoverScan } = await import(helperUrl);
  const payloads = [
    { covers_in_progress: false },
    { covers_in_progress: true },
  ];
  const observedPaths = [];
  // Only polling moves this clock, so a busy machine cannot use up the limit.
  let currentTime = 0;
  const activeStatus = await waitForStatusCoverScan({
    async get(url) {
      observedPaths.push(url);
      const payload = payloads.shift() ?? { covers_in_progress: false };
      return {
        ok: () => true,
        async json() { return payload; },
      };
    },
  }, { timeoutMs: 100, pollMs: 1, now: () => currentTime, sleep: async (milliseconds) => { currentTime += milliseconds; } });
  assert.equal(activeStatus.covers_in_progress, true);
  assert.deepEqual(observedPaths, ['/status', '/status']);

  const actions = read('tests/e2e/actions/appBarActions.js');
  // An open menu keeps its rows until it closes: the row is read from the menu as it stands, and a
  // menu opened before the cover run began is reopened instead of waited on.
  assert.match(
    actions,
    /expectActiveCoverScanAction[\s\S]*coverActionButton[\s\S]*reopenStatusMenu[\s\S]*Cancel Album Cover Scan[\s\S]*cancel-cover-scan/,
  );
  assert.doesNotMatch(
    actions.match(/async expectActiveCoverScanAction[\s\S]*?\n  }/)?.[0] || '',
    /await expect\(/,
  );
  assert.doesNotMatch(
    actions.match(/async expectActiveCoverScanAction[\s\S]*?\n  }/)?.[0] || '',
    /\.click\(/,
  );

  const spec = read('tests/e2e/scanPerformance/scanPerformance.spec.js');
  const scenarioStart = spec.indexOf('test(`${SCAN_PAGE_CASE_ID}');
  const nextScenario = spec.indexOf('test(`${SCAN_CANCEL_CASE_ID}', scenarioStart);
  const scenario = spec.slice(scenarioStart, nextScenario);
  assert.match(
    scenario,
    /async \(\{[\s\S]*?\n\s*stepLogger,\n\s*\}\) => \{/,
  );
  assert.doesNotMatch(
    scenario,
    /\n\s*testInfo,\n\s*\}\) => \{/,
  );
  assert.match(
    scenario,
    /appBarActions\.openStatusMenu\(\)[\s\S]*Promise\.all\(\[[\s\S]*waitForStatusCoverScan\(statusSampler[\s\S]*appBarActions\.expectActiveCoverScanAction\(\{ timeout: 120000 \}\)[\s\S]*appBarActions\.dismissStatusMenu\(\)[\s\S]*waitForStatusIdle\(statusSampler/,
  );
  assert.doesNotMatch(
    scenario,
    /waitForStatusCoverScan\(request,\s*\{ timeoutMs: 1000 \}\)/,
  );
});

test('scan-cold arms discovery observation before navigation can expose the short phase', () => {
  const spec = read('tests/e2e/scanPerformance/scanPerformance.spec.js');
  const scenarioStart = spec.indexOf('test(`${COLD_CASE_ID}');
  const scenarioEnd = spec.indexOf('test(`${CACHED_CASE_ID}', scenarioStart);
  assert.ok(scenarioStart >= 0 && scenarioEnd > scenarioStart, 'Expected cold scan scenario.');
  const scenario = spec.slice(scenarioStart, scenarioEnd);
  const samplerStart = scenario.indexOf('await statusSampler.start()');
  const observation = scenario.indexOf('const discoveryVisiblePromise');
  const recordedDiscovery = scenario.indexOf('waitForStatusDiscovery(statusSampler');
  const navigation = scenario.indexOf('galleryActions.goto()');

  assert.ok(samplerStart >= 0 && observation >= 0 && recordedDiscovery >= 0 && navigation >= 0);
  assert.ok(
    samplerStart < observation && observation < recordedDiscovery && recordedDiscovery < navigation,
    'Discovery observation must be armed before navigation exposes the ephemeral phase.',
  );
});

test('metadata scan checks the busy indicator before long-lived artist navigation', () => {
  const spec = read('tests/e2e/scanPerformance/scanPerformance.spec.js');
  const scenarioStart = spec.indexOf('test(`${METADATA_CASE_ID}');
  assert.ok(scenarioStart >= 0, 'Expected the metadata scan performance scenario.');
  const scenario = spec.slice(scenarioStart);
  const busyIndicatorCheck = scenario.indexOf(
    "stepLogger.step('Keep the busy scan indicator left click inert",
  );
  const artistNavigation = scenario.indexOf(
    "stepLogger.step('Open the existing metadata artist",
  );

  assert.ok(busyIndicatorCheck >= 0, 'Expected the busy scan indicator assertion.');
  assert.ok(artistNavigation >= 0, 'Expected the existing-artist navigation step.');
  assert.ok(
    busyIndicatorCheck < artistNavigation,
    'The busy assertion must run while the freshly-started scan is still known active.',
  );
});

test('album-details selection supports production prewarming without a click-time response', () => {
  const actions = read('tests/e2e/actions/galleryActions.js');
  const albumCard = read('tests/e2e/poms/albumCard.js');
  const methodStart = actions.indexOf('async selectAlbumDetailsByIdentityAndReadPayload(');
  const methodEnd = actions.indexOf('\n  albumCoverByName(', methodStart);
  assert.ok(methodStart >= 0 && methodEnd > methodStart, 'Expected album-details selection helper.');
  const method = actions.slice(methodStart, methodEnd);

  assert.doesNotMatch(method, /waitForResponse/u);
  assert.match(method, /clickDetailsByIdentity/u);
  assert.match(method, /waitForOpenDetailsIdentity/u);
  assert.match(method, /page\.on\('response'/u);
  assert.match(method, /authenticatedPageGet/u);
  assert.match(method, /\/album-details\?album_key=/u);
  assert.match(method, /Album details identity mismatch/u);
  assert.match(
    albumCard,
    /waitForOpenDetailsIdentity[\s\S]*trackModalTrackRowSelector[\s\S]*waitForOpenDetailsHeaderIdentity/u,
    'The fallback must prove the exact clicked modal identity is fully loaded.',
  );
  assert.match(
    albumCard,
    /waitForOpenDetailsHeaderIdentity[\s\S]*exactNormalizedText\(title\)/u,
    'The layout-aware header fallback must prove the exact clicked album title.',
  );
});

test('decoded gallery window ignores offscreen native-lazy cards until real traversal brings them into view', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const {
    hasFirstDecodedVisibleGalleryCover,
    readDecodedProductionCardWindow,
  } = await import(moduleUrl);
  class FakeElement {
    constructor(bounds = {}) {
      this.bounds = {
        left: 0,
        top: 0,
        right: 0,
        bottom: 0,
        width: 0,
        height: 0,
        ...bounds,
      };
    }

    getBoundingClientRect() { return this.bounds; }
  }
  class FakeImageElement extends FakeElement {
    constructor({ complete, naturalWidth, productionSrc, loading }) {
      super();
      this.complete = complete;
      this.naturalWidth = naturalWidth;
      this.currentSrc = productionSrc;
      this.attributes = new Map([
        ['data-production-cover-src', productionSrc],
        ['loading', loading],
      ]);
    }

    getAttribute(name) { return this.attributes.get(name) || ''; }
  }
  const card = (key, bounds, image, sectionKey = 'artist:primary') => ({
    getBoundingClientRect() { return bounds; },
    getAttribute(name) { return name === 'data-gallery-card-key' ? key : ''; },
    querySelector() { return image; },
    closest() { return { getAttribute() { return sectionKey; } }; },
  });
  const gallery = new FakeElement({ left: 0, top: 0, right: 500, bottom: 500, width: 500, height: 500 });
  const visibleImage = new FakeImageElement({
    complete: true,
    naturalWidth: 480,
    productionSrc: '/cover?path=visible',
    loading: 'eager',
  });
  const offscreenLazyImage = new FakeImageElement({
    complete: false,
    naturalWidth: 0,
    productionSrc: '/cover?path=near',
    loading: 'lazy',
  });
  const cards = [
    card('visible', { left: 20, top: 20, right: 220, bottom: 320, width: 200, height: 300 }, visibleImage),
    card('no-art', { left: 240, top: 20, right: 440, bottom: 320, width: 200, height: 300 }, null),
    card('no-art', { left: 240, top: 330, right: 440, bottom: 490, width: 200, height: 160 }, null, 'artist:featured'),
    card('near', { left: 20, top: 620, right: 220, bottom: 920, width: 200, height: 300 }, offscreenLazyImage),
  ];
  const originals = {
    document: globalThis.document,
    HTMLElement: globalThis.HTMLElement,
    HTMLImageElement: globalThis.HTMLImageElement,
    scheduler: globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__,
  };
  globalThis.HTMLElement = FakeElement;
  globalThis.HTMLImageElement = FakeImageElement;
  globalThis.document = {
    querySelector(selector) { return selector === '#albums-scroll' ? gallery : null; },
    querySelectorAll(selector) { return selector === '.album-card' ? cards : []; },
  };
  globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__ = {
    active: 0,
    queuedVisible: 0,
    queuedNear: 0,
    queuedBackground: 0,
  };
  const args = {
    cardSelector: '.album-card',
    coverImageSelector: '.cover img',
    galleryScrollSelector: '#albums-scroll',
  };
  try {
    assert.equal(readDecodedProductionCardWindow(args), true);
    assert.deepEqual(readDecodedProductionCardWindow({ ...args, snapshot: true }), {
      candidateCount: 1,
      visibleCardKeys: ['visible', 'no-art', 'no-art'],
      visibleCardOccurrenceKeys: ['artist:primary\u0000visible', 'artist:primary\u0000no-art', 'artist:featured\u0000no-art'],
      decodedCards: [{ key: 'visible', productionSrc: '/cover?path=visible' }],
      schedulerSettled: true,
      terminalCount: 0,
    });
    globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__ = {
      active: 2,
      activeForeground: 0,
      foregroundIdle: true,
      queuedVisible: 0,
      queuedNear: 0,
      queuedBackground: 10,
    };
    assert.equal(
      readDecodedProductionCardWindow(args),
      true,
      'background-only cover work must not block a settled visible card window',
    );
    visibleImage.attributes.set('data-production-cover-src', '');
    assert.equal(
      hasFirstDecodedVisibleGalleryCover(args),
      true,
      'first-cover paint accepts decoded server markup before hydration metadata arrives',
    );
    assert.deepEqual(
      hasFirstDecodedVisibleGalleryCover({ ...args, sources: true }).sources,
      ['/cover?path=visible'],
      'the diagnostic read lists exactly the covers the wait accepts',
    );
    visibleImage.complete = false;
    visibleImage.naturalWidth = 0;
    assert.equal(hasFirstDecodedVisibleGalleryCover(args), false);
    assert.equal(readDecodedProductionCardWindow(args), false, 'one positive intersecting candidate is required and must settle');
    cards[0].getBoundingClientRect = () => ({
      left: 20, top: 20, right: 20, bottom: 320, width: 0, height: 300,
    });
    assert.equal(readDecodedProductionCardWindow(args), false, 'zero-size cards cannot satisfy the visible candidate contract');
  } finally {
    if (originals.document === undefined) delete globalThis.document;
    else globalThis.document = originals.document;
    if (originals.HTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = originals.HTMLElement;
    if (originals.HTMLImageElement === undefined) delete globalThis.HTMLImageElement;
    else globalThis.HTMLImageElement = originals.HTMLImageElement;
    if (originals.scheduler === undefined) delete globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__;
    else globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__ = originals.scheduler;
  }

  const pom = read('tests/e2e/poms/galleryPage.js');
  const traversal = read('tests/e2e/actions/galleryActions.js');
  assert.match(pom, /cardBounds\.width > 0[\s\S]*entry\.key && entry\.intersects[\s\S]*const expectedCoverEntries = entries\.filter\(\(entry\) => entry\.expectedCover\)[\s\S]*const coveredEntries = expectedCoverEntries\.filter\(\(entry\) => entry\.productionSrc\)/);
  assert.match(pom, /if \(windowState\.candidateCount === 0\)[\s\S]*coveredEntries\.length === expectedCoverEntries\.length/);
  assert.match(traversal, /scrollGalleryBy\(deltaY\)[\s\S]*waitForGalleryScrollMovement/);
  assert.match(traversal, /page\.mouse\.wheel\(0, deltaY\)/);
});

test('decoded gallery window ignores terminal no-art cards while enforcing the required production-cover count', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { readDecodedProductionCardWindow } = await import(moduleUrl);
  class FakeElement {
    constructor(bounds = {}) {
      this.bounds = bounds;
    }

    getBoundingClientRect() { return this.bounds; }
  }
  class FakeImageElement extends FakeElement {
    constructor({ naturalWidth, productionSrc }) {
      super({});
      this.complete = true;
      this.naturalWidth = naturalWidth;
      this.productionSrc = productionSrc;
    }

    getAttribute(name) {
      return name === 'data-production-cover-src' ? this.productionSrc : '';
    }
  }
  const visibleBounds = {
    left: 20,
    top: 20,
    right: 220,
    bottom: 320,
    width: 200,
    height: 300,
  };
  const card = (key, image = null, album = {}) => ({
    getBoundingClientRect() { return visibleBounds; },
    getAttribute(name) { return name === 'data-gallery-card-key' ? key : ''; },
    querySelector(selector) {
      if (selector === '.cover img') return image;
      if (selector === '[data-open-tracklist="1"][data-album]') {
        return { getAttribute: name => name === 'data-album' ? JSON.stringify(album) : '' };
      }
      if (selector === '[data-album-artbox-state]') {
        return image ? null : {
          getAttribute: name => name === 'data-album-artbox-state' ? 'empty' : '',
        };
      }
      return null;
    },
  });
  const gallery = new FakeElement({
    left: 0,
    top: 0,
    right: 500,
    bottom: 500,
    width: 500,
    height: 500,
  });
  const firstDecodedCover = new FakeImageElement({
    naturalWidth: 480,
    productionSrc: '/cover/firstCoverReference000',
  });
  const secondDecodedCover = new FakeImageElement({
    naturalWidth: 480,
    productionSrc: '/cover/secondCoverReference00',
  });
  const cards = [
    card('first', firstDecodedCover, { cover_ref: 'firstCoverReference000' }),
    card('second', secondDecodedCover),
    card('legitimate-no-art'),
  ];
  const originals = {
    document: globalThis.document,
    HTMLElement: globalThis.HTMLElement,
    HTMLImageElement: globalThis.HTMLImageElement,
    scheduler: globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__,
  };
  globalThis.HTMLElement = FakeElement;
  globalThis.HTMLImageElement = FakeImageElement;
  globalThis.document = {
    querySelector(selector) { return selector === '#albums-scroll' ? gallery : null; },
    querySelectorAll(selector) { return selector === '.album-card' ? cards : []; },
  };
  globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__ = {
    active: 0,
    queuedVisible: 0,
    queuedNear: 0,
    queuedBackground: 0,
  };
  const args = {
    cardSelector: '.album-card',
    coverImageSelector: '.cover img',
    galleryScrollSelector: '#albums-scroll',
    minimumDecodedCount: 2,
  };
  try {
    assert.equal(
      readDecodedProductionCardWindow(args),
      true,
      'a legitimate no-art card must not block two decoded production covers',
    );
    cards.push(card('covered-without-image', null, { cover_ref: 'expectedCoverReference' }));
    assert.equal(
      readDecodedProductionCardWindow(args),
      false,
      'an album with a production cover must not be mistaken for an intentional no-art placeholder',
    );
    cards.pop();
    secondDecodedCover.naturalWidth = 0;
    secondDecodedCover.complete = false;
    assert.equal(
      readDecodedProductionCardWindow(args),
      false,
      'a terminal production-cover failure must not satisfy the required decoded-cover count',
    );
    cards.splice(0, cards.length,
      card('no-art-one'),
      card('no-art-two'));
    assert.equal(readDecodedProductionCardWindow(args), false);
    assert.equal(
      readDecodedProductionCardWindow({ ...args, allowIntentionalNoCoverWindow: true }),
      true,
      'an explicit no-cover window may settle only when every visible card is an intentional placeholder',
    );
  } finally {
    if (originals.document === undefined) delete globalThis.document;
    else globalThis.document = originals.document;
    if (originals.HTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = originals.HTMLElement;
    if (originals.HTMLImageElement === undefined) delete globalThis.HTMLImageElement;
    else globalThis.HTMLImageElement = originals.HTMLImageElement;
    if (originals.scheduler === undefined) delete globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__;
    else globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__ = originals.scheduler;
  }
});

test('FTC-COVERS-014 ends visible-cover timing at decode before collecting visual evidence', () => {
  const searchActions = read('tests/e2e/actions/searchToolbarActions.js');
  const helper = read('tests/e2e/helpers/galleryCoverStabilityHelpers.js');
  const spec = read('tests/e2e/specs/galleryCoverStability.spec.js');
  const coverRuntime = read('music_app/static/js/runtime/modal-and-overlay-helpers.js');
  const submissionBoundary = searchActions.indexOf('options.recordSubmissionBoundary()');
  const enterSubmission = searchActions.indexOf("await this.searchToolbar.input.press('Enter')");
  const timerStart = spec.indexOf('visibleCoverStartedAt = await readPagePerformanceNow(page)');
  const searchSubmission = spec.indexOf("await searchToolbarActions.search('Joseph'");
  const nativeDecode = helper.indexOf('await element.decode()');
  const capturedDecodeBoundary = helper.indexOf("element.getAttribute('data-cover-decoded-at-ms')");
  const decodedBoundary = helper.indexOf('const decodedAtMs =');
  const bounds = helper.indexOf('await image.boundingBox()');
  const pixels = helper.indexOf('new OffscreenCanvas(64, 64)');
  const screenshot = helper.indexOf("await image.screenshot({ animations: 'disabled' })");

  assert.ok(submissionBoundary >= 0, 'the search action must expose the real user submission boundary');
  assert.ok(enterSubmission > submissionBoundary, 'timing must begin immediately before the real Enter submission');
  assert.ok(searchSubmission >= 0, 'the scenario must submit the Joseph search through the search action');
  assert.ok(timerStart > searchSubmission, 'the timer must be armed by the search submission callback');
  assert.ok(nativeDecode >= 0, 'the helper must wait for native decoded image readiness');
  assert.ok(capturedDecodeBoundary > nativeDecode, 'the helper must read the app-captured native decode boundary after verifying decode');
  assert.ok(decodedBoundary > capturedDecodeBoundary, 'the measured boundary must be selected from the captured decode timestamp');
  assert.ok(pixels > decodedBoundary, 'pixel evidence must remain after the native decode timestamp');
  assert.ok(bounds > pixels, 'bounding-box evidence must remain outside the native decode timer');
  assert.ok(screenshot > bounds, 'screenshot evidence must remain after decoded timing');
  assert.match(spec, /async recordSubmissionBoundary\(\)\s*\{\s*visibleCoverStartedAt = await readPagePerformanceNow\(page\);/);
  assert.match(spec, /startedAtMs: visibleCoverStartedAt/);
  assert.match(spec, /visibleCoverElapsedMs = baseline\.decodedElapsedMs/);
  assert.doesNotMatch(helper, /expect\.poll/);
  assert.match(spec, /VISIBLE_COVER_BUDGET = Object\.freeze\(\{ targetMaximum: 1000, graceMs: 200 \}\)/);
  assert.match(spec, /expectTimingBudget\([\s\S]*?visibleCoverElapsedMs,[\s\S]*?VISIBLE_COVER_BUDGET/);
  assert.match(spec, /formatTimingBudgetOutcome\('Visible Joseph cover', timingOutcome\)/);
  assert.match(helper, /visualState: element\.getAttribute\('data-cover-visual-state'\)/);
  assert.match(coverRuntime, /imageElement\.decode\(\)/);
  assert.match(coverRuntime, /data-cover-decoded-at-ms/);
  assert.match(coverRuntime, /performance\.now\(\)/);
  assert.match(helper, /capturedDecodedAtMs/);
  assert.match(helper, /capturedDecodedAtMs\s*>=\s*Number\(startedAtMs\)/);
  assert.match(helper, /visibility: getComputedStyle\(element\)\.visibility/);
  assert.match(helper, /expectAlbumCardCoverPresentationReady/);
  assert.match(spec, /expectAlbumCardCoverPresentationReady\(expect, baseline\)/);
  assert.match(
    helper,
    /JOSEPH_PREVIEW_RESPONSE_HASH = '84b7ef18d9c825fcedfb872a40835b7d9667f497936b0ad2ba526ff096531568'/,
  );
  assert.doesNotMatch(
    helper,
    /18b5b37bf116826dfe9f2fafd64ee6338e2128b907e0d6c9ce42cad94c8a10a3/,
  );
  assert.match(
    spec,
    /const baselineResponse = await coverTraffic\.waitForResponse\(baseline\.productionSrc\);\s*expectJosephCoverRouteResponse\(expect, baselineResponse, \{ josephReference \}\);/,
  );
  assert.doesNotMatch(spec, /page\.(?:route|evaluate|addInitScript|setContent)\s*\(/);
});

test('FTC-COVERS-015 keeps an exact committed Windows zoom-detail visual digest', () => {
  const helper = read('tests/e2e/helpers/galleryCoverStabilityHelpers.js');
  assert.match(
    helper,
    /JOSEPH_ZOOMED_DETAIL_HASH = '12efccbc8b10d830762730e24dfe35d8c9738abbbefb0027f8a55592cdd3059c'/u,
  );
  assert.match(
    helper,
    /createHash\('sha256'\)\.update\(screenshot\)\.digest\('hex'\)/u,
  );
});

test('gallery placeholder readiness requires a named intentional no-art scenario', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const actions = new GalleryActions({});

  await assert.rejects(
    actions.waitForVisibleGalleryCoversLoaded({ allowPlaceholder: true }),
    /named placeholderScenario/,
  );

  const realAppSources = [
    'tests/e2e/helpers/utilityPerformanceHelpers.js',
    'tests/e2e/helpers/realAppBenchmarkHelpers.js',
    'tests/e2e/helpers/appOpenAllArtistsHelpers.js',
    'tests/e2e/helpers/allArtistsResponsivenessHelpers.js',
    ...fs.readdirSync(path.join(repoRoot, 'tests/e2e/syntheticLargeLibrary'))
      .filter((name) => name.endsWith('.js'))
      .map((name) => `tests/e2e/syntheticLargeLibrary/${name}`),
  ];
  for (const relativePath of realAppSources) {
    const source = read(relativePath);
    assert.doesNotMatch(source, /allowPlaceholder\s*:\s*true/, relativePath);
    assert.doesNotMatch(source, /requireLocalImage\s*:\s*false/, relativePath);
  }
});

test('gallery scrolling uses Playwright input instead of evaluated DOM mutation', () => {
  const gallery = read('tests/e2e/actions/galleryActions.js');

  assert.match(gallery, /scrollIntoViewIfNeeded\(\)/);
  assert.match(gallery, /page\.mouse\.wheel\(0, deltaY\)/);
  assert.doesNotMatch(gallery, /scrollTop\s*=/);
  assert.doesNotMatch(gallery, /\.scrollIntoView\s*\(/);
});

test('gallery scroll movement waits for the matching production virtual-grid render', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { hasSettledVirtualGalleryRender } = await import(moduleUrl);
  class FakeElement {}
  const gallery = new FakeElement();
  gallery.scrollTop = 480;
  const originalDocument = globalThis.document;
  const originalHTMLElement = globalThis.HTMLElement;
  const originalDiagnostics = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  globalThis.HTMLElement = FakeElement;
  globalThis.document = {
    querySelector(selector) {
      assert.equal(selector, '#albums-scroll');
      return gallery;
    },
  };
  globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = {
    latestScroll: {
      renderGeneration: 4,
      renderRafOwner: 12,
      scrollTop: 480,
    },
    latestRender: {
      renderGeneration: 4,
      renderRafOwner: 11,
      viewportTop: 480,
    },
  };

  try {
    const probe = {
      expectedDirection: 1,
      galleryScrollSelector: '#albums-scroll',
      priorPosition: 0,
    };
    assert.equal(
      hasSettledVirtualGalleryRender(probe),
      false,
      'Scroll movement alone must not release traversal before its render frame.',
    );
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.renderRafOwner = 12;
    assert.equal(
      hasSettledVirtualGalleryRender(probe),
      true,
      'The matching render owner and viewport release the next locator read.',
    );
  } finally {
    if (originalDocument === undefined) delete globalThis.document;
    else globalThis.document = originalDocument;
    if (originalHTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = originalHTMLElement;
    if (originalDiagnostics === undefined) delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
    else globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = originalDiagnostics;
  }
});

test('mounted gallery checkpoints wait for the final unchanged virtual-grid measurement', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { hasSettledVirtualGalleryMeasurement } = await import(moduleUrl);
  class FakeElement {}
  const gallery = new FakeElement();
  Object.assign(gallery, { scrollTop: 480 });
  const originalDocument = globalThis.document;
  const originalHTMLElement = globalThis.HTMLElement;
  const originalDiagnostics = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  globalThis.HTMLElement = FakeElement;
  globalThis.document = {
    querySelector(selector) {
      assert.equal(selector, '#albums-scroll');
      return gallery;
    },
  };
  globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = {
    latestScroll: { renderGeneration: 4, renderRafOwner: 12, scrollTop: 480 },
    latestRender: { renderGeneration: 4, renderRafOwner: 12, viewportTop: 480 },
    latestMeasurement: { changed: true, renderGeneration: 4, scrollTop: 480 },
  };

  try {
    assert.equal(
      hasSettledVirtualGalleryMeasurement({ galleryScrollSelector: '#albums-scroll' }),
      false,
      'A measurement that changed row geometry still has stabilization work to finish.',
    );
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestMeasurement.changed = false;
    assert.equal(
      hasSettledVirtualGalleryMeasurement({ galleryScrollSelector: '#albums-scroll' }),
      true,
      'The checkpoint settles only after an unchanged measurement matches the rendered viewport.',
    );
  } finally {
    if (originalDocument === undefined) delete globalThis.document;
    else globalThis.document = originalDocument;
    if (originalHTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = originalHTMLElement;
    if (originalDiagnostics === undefined) delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
    else globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = originalDiagnostics;
  }
});

test('after a resize the gallery settles only once the grid has laid out and measured its current width', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { hasSettledVirtualGalleryMeasurement } = await import(moduleUrl);
  class FakeElement {}
  const gallery = new FakeElement();
  Object.assign(gallery, { scrollTop: 3258, clientWidth: 1164 });
  const originalDocument = globalThis.document;
  const originalHTMLElement = globalThis.HTMLElement;
  const originalDiagnostics = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  globalThis.HTMLElement = FakeElement;
  globalThis.document = { querySelector: () => gallery };
  // FTC-GALLERY-032: the earlier layout at 924 px is settled at the old scroll position; the viewport grew since.
  const grid = {
    latestScroll: { renderGeneration: 4, renderRafOwner: 12, scrollTop: 3258 },
    latestRender: { renderGeneration: 4, renderRafOwner: 12, viewportTop: 3258 },
    latestMeasurement: { changed: false, renderGeneration: 4, scrollTop: 3258 },
    lastByType: {
      'resize-applied': { sequence: 20, layoutWidth: 920 },
      'measure-completed': { sequence: 21, changed: false },
    },
  };
  globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = grid;
  const args = { galleryScrollSelector: '#albums-scroll', atCurrentWidth: true };

  try {
    assert.equal(hasSettledVirtualGalleryMeasurement({ galleryScrollSelector: '#albums-scroll' }), true,
      'Without the option only the latest measurement counts.');
    assert.equal(hasSettledVirtualGalleryMeasurement(args), false,
      'The layout at the old width is not the settled gallery: its scroll move is still to come.');
    grid.lastByType['resize-applied'] = { sequence: 30, layoutWidth: 1160 };
    assert.equal(hasSettledVirtualGalleryMeasurement(args), false,
      'A layout at the new width that has not been measured since is not settled.');
    Object.assign(gallery, { scrollTop: 2399 });
    grid.lastByType['measure-completed'] = { sequence: 31, changed: false };
    Object.assign(grid.latestScroll, { scrollTop: 2399 });
    Object.assign(grid.latestRender, { viewportTop: 2399 });
    Object.assign(grid.latestMeasurement, { scrollTop: 2399 });
    assert.equal(hasSettledVirtualGalleryMeasurement(args), true,
      'Laid out and measured at the current width, at the scroll position that layout moved to.');
  } finally {
    if (originalDocument === undefined) delete globalThis.document;
    else globalThis.document = originalDocument;
    if (originalHTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = originalHTMLElement;
    if (originalDiagnostics === undefined) delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
    else globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = originalDiagnostics;
  }
});

test('gallery scroll boundary settles only with current matching virtual-grid diagnostics', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { hasSettledVirtualGalleryRender } = await import(moduleUrl);
  class FakeElement {}
  const gallery = new FakeElement();
  Object.assign(gallery, {
    clientHeight: 600,
    scrollHeight: 1800,
    scrollTop: 1200,
  });
  const originalDocument = globalThis.document;
  const originalHTMLElement = globalThis.HTMLElement;
  const originalDiagnostics = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  globalThis.HTMLElement = FakeElement;
  globalThis.document = {
    querySelector(selector) {
      assert.equal(selector, '#albums-scroll');
      return gallery;
    },
  };
  globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = {
    latestScroll: {
      renderGeneration: 7,
      renderRafOwner: 21,
      scrollTop: 1200,
    },
    latestRender: {
      renderGeneration: 7,
      renderRafOwner: 20,
      viewportTop: 1200,
    },
  };

  try {
    const downBoundaryProbe = {
      expectedDirection: 1,
      galleryScrollSelector: '#albums-scroll',
      priorPosition: 1200,
    };
    assert.equal(
      hasSettledVirtualGalleryRender(downBoundaryProbe),
      false,
      'A boundary must not settle while the render owner is stale.',
    );
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.renderRafOwner = 21;
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.renderGeneration = 6;
    assert.equal(
      hasSettledVirtualGalleryRender(downBoundaryProbe),
      false,
      'A boundary must not settle across render generations.',
    );
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.renderGeneration = 7;
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestScroll.scrollTop = 1190;
    assert.equal(
      hasSettledVirtualGalleryRender(downBoundaryProbe),
      false,
      'A boundary must not settle with a stale scroll diagnostic.',
    );
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestScroll.scrollTop = 1200;
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.viewportTop = 1190;
    assert.equal(
      hasSettledVirtualGalleryRender(downBoundaryProbe),
      false,
      'A boundary must not settle with a stale rendered viewport.',
    );
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.viewportTop = 1200;
    assert.equal(
      hasSettledVirtualGalleryRender(downBoundaryProbe),
      true,
      'The live lower boundary settles once its diagnostics fully match.',
    );

    gallery.scrollTop = 0;
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestScroll.scrollTop = 0;
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.viewportTop = 0;
    assert.equal(
      hasSettledVirtualGalleryRender({ ...downBoundaryProbe, expectedDirection: -1, priorPosition: 0 }),
      true,
      'The live upper boundary follows the same settled diagnostic contract.',
    );
  } finally {
    if (originalDocument === undefined) delete globalThis.document;
    else globalThis.document = originalDocument;
    if (originalHTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = originalHTMLElement;
    if (originalDiagnostics === undefined) delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
    else globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = originalDiagnostics;
  }
});

test('decoded gallery traversal settles the current virtual window before every wheel step', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const events = [];
  const settledWindows = [
    { decodedCards: [{ key: 'album-a', productionSrc: '/cover/a' }] },
    { decodedCards: [{ key: 'album-b', productionSrc: '/cover/b' }] },
  ];
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow() {
      const windowState = settledWindows.shift();
      events.push(`settled:${windowState.decodedCards[0].key}`);
      return windowState;
    },
    async waitForGalleryScrollMovement() {
      events.push('moved');
    },
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 600,
    maxScrollTop: 1200,
    scrollTop: 0,
  });
  actions.scrollGalleryBy = async (deltaY) => events.push(`wheel:${deltaY}`);

  const observed = await actions.traverseDistinctDecodedGalleryCards(2);

  assert.deepEqual(observed.map((entry) => entry.key), ['album-a', 'album-b']);
  assert.deepEqual(events, ['settled:album-a', 'wheel:420', 'moved', 'settled:album-b']);
  const gallery = read('tests/e2e/actions/galleryActions.js');
  const traversalStart = gallery.indexOf('async traverseDistinctDecodedGalleryCards');
  const traversalEnd = gallery.indexOf('\n  async waitForCoverSchedulerIdle', traversalStart);
  const traversal = gallery.slice(traversalStart, traversalEnd);
  assert.match(traversal, /waitForDecodedProductionCardWindow/);
  assert.match(traversal, /waitForGalleryScrollMovement/);
  assert.doesNotMatch(traversal, /waitForTimeout/);
});

test('mounted gallery continuity checkpoint settles the visible production card window after scrolling', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const events = [];
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow(options) {
      events.push({ action: 'settled-production-window', options });
      return {
        candidateCount: 3,
        decodedCards: [
          { key: 'album-a', productionSrc: '/cover/a' },
          { key: 'album-b', productionSrc: '/cover/b' },
          { key: 'album-c', productionSrc: '/cover/c' },
        ],
        schedulerSettled: true,
        terminalCount: 0,
      };
    },
    async waitForVirtualGalleryMeasurementSettled(options) {
      events.push({ action: 'virtual-grid-measurement-settled', options });
    },
  });
  actions.scrollGalleryToMiddle = async () => events.push({ action: 'scroll-middle' });
  actions.waitForVisibleGalleryCoversLoaded = async (options) => {
    events.push({ action: 'minimum-visible-covers', options });
  };
  actions.readGalleryScrollState = async () => {
    events.push({ action: 'read-scroll' });
    return { maxScrollTop: 2400, scrollTop: 1200 };
  };

  const checkpoint = await actions.prepareMountedGalleryContinuityCheckpoint({
    minimumDecodedCovers: 2,
  });

  assert.deepEqual(events, [
    { action: 'scroll-middle' },
    {
      action: 'settled-production-window',
      options: { minimumDecodedCount: 2, timeout: 60000 },
    },
    { action: 'virtual-grid-measurement-settled', options: { timeout: 60000 } },
    { action: 'read-scroll' },
  ]);
  assert.deepEqual(checkpoint, {
    decodedCoverCount: 2,
    maxScrollTop: 2400,
    scrollTop: 1200,
  });
});

test('decoded gallery traversal continues past its requested count until a settled target eviction', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const events = [];
  const settledWindows = [
    { decodedCards: [
      { key: 'new-album-a', productionSrc: '/cover/new-a' },
      { key: 'new-album-b', productionSrc: '/cover/new-b' },
    ] },
    { decodedCards: [
      { key: 'later-album-a', productionSrc: '/cover/later-a' },
      { key: 'later-album-b', productionSrc: '/cover/later-b' },
    ] },
  ];
  const targetCacheStates = [true, false];
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow() {
      const windowState = settledWindows.shift();
      events.push(`settled:${windowState.decodedCards.map((entry) => entry.key).join(',')}`);
      return windowState;
    },
    async waitForGalleryScrollMovement() {
      events.push('moved');
    },
    async waitForCoverSchedulerIdle() {
      events.push('scheduler-idle');
    },
    async readCoverCacheState(productionUrl) {
      const active = targetCacheStates.shift();
      events.push(`cache:${productionUrl}:${active ? 'active' : 'inactive'}`);
      return { active };
    },
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 600,
    maxScrollTop: 1200,
    scrollTop: 0,
  });
  actions.scrollGalleryBy = async (deltaY) => events.push(`wheel:${deltaY}`);

  const observed = await actions.traverseDistinctDecodedGalleryCards(2, {
    untilCoverEvicted: '/cover/retained',
  });

  assert.deepEqual(observed, [
    { key: 'new-album-a', productionSrc: '/cover/new-a' },
    { key: 'new-album-b', productionSrc: '/cover/new-b' },
  ]);
  assert.deepEqual(events, [
    'settled:new-album-a,new-album-b',
    'scheduler-idle',
    'cache:/cover/retained:active',
    'wheel:420',
    'moved',
    'settled:later-album-a,later-album-b',
    'scheduler-idle',
    'cache:/cover/retained:inactive',
  ]);
});

test('decoded gallery traversal fails at max steps while its settled eviction target remains active', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const events = [];
  const settledWindows = ['album-a', 'album-b'].map((key) => ({
    decodedCards: [{ key, productionSrc: `/cover/${key}` }],
  }));
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow() {
      const windowState = settledWindows.shift();
      events.push(`settled:${windowState.decodedCards[0].key}`);
      return windowState;
    },
    async waitForGalleryScrollMovement() {
      events.push('moved');
    },
    async waitForCoverSchedulerIdle() {
      events.push('scheduler-idle');
    },
    async readCoverCacheState(productionUrl) {
      events.push(`cache:${productionUrl}:active`);
      return { active: true };
    },
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 600,
    maxScrollTop: 1200,
    scrollTop: 0,
  });
  actions.scrollGalleryBy = async (deltaY) => events.push(`wheel:${deltaY}`);

  await assert.rejects(actions.traverseDistinctDecodedGalleryCards(1, {
    maxSteps: 2,
    untilCoverEvicted: '/cover/retained',
  }));
  assert.deepEqual(events, [
    'settled:album-a',
    'scheduler-idle',
    'cache:/cover/retained:active',
    'wheel:420',
    'moved',
    'settled:album-b',
    'scheduler-idle',
    'cache:/cover/retained:active',
  ]);
});

test('decoded gallery traversal bounds a final viewport batch overshoot to the requested insertion-order count', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const entry = (index) => ({ key: `album-${index}`, productionSrc: `/cover/${index}` });
  const settledWindows = [
    { decodedCards: Array.from({ length: 46 }, (_value, index) => entry(index)) },
    { decodedCards: Array.from({ length: 6 }, (_value, index) => entry(index + 46)) },
  ];
  const wheelDeltas = [];
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow() { return settledWindows.shift(); },
    async waitForGalleryScrollMovement() {},
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 600,
    maxScrollTop: 1200,
    scrollTop: 0,
  });
  actions.scrollGalleryBy = async (deltaY) => wheelDeltas.push(deltaY);

  const observed = await actions.traverseDistinctDecodedGalleryCards(48);

  assert.equal(observed.length, 48);
  assert.equal(new Set(observed.map((item) => item.key)).size, 48);
  assert.deepEqual(observed.map((item) => item.key), Array.from({ length: 48 }, (_value, index) => `album-${index}`));
  assert.deepEqual(wheelDeltas, [420]);
});

test('decoded gallery traversal still fails when two bounded windows remain below 48 unique cards', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const entry = (index) => ({ key: `short-${index}`, productionSrc: `/cover/short-${index}` });
  const settledWindows = [
    { decodedCards: Array.from({ length: 46 }, (_value, index) => entry(index)) },
    { decodedCards: [entry(46)] },
  ];
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow() { return settledWindows.shift(); },
    async waitForGalleryScrollMovement() {},
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 600,
    maxScrollTop: 1200,
    scrollTop: 0,
  });
  actions.scrollGalleryBy = async () => {};

  await assert.rejects(
    actions.traverseDistinctDecodedGalleryCards(48, { maxSteps: 2 }),
    /Expected 48 distinct decoded gallery cards, observed 47 after 2 settled virtual windows \(max 2\)/,
  );
});

test('decoded gallery traversal settles the bottom window then reverses through missed windows', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const events = [];
  const settledWindows = ['album-a', 'album-b', 'album-c'].map((key) => ({
    decodedCards: [{ key, productionSrc: `/cover/${key}` }],
  }));
  const scrollStates = [
    { clientHeight: 600, maxScrollTop: 1200, scrollTop: 0 },
    { clientHeight: 600, maxScrollTop: 1200, scrollTop: 1200 },
  ];
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow() {
      const windowState = settledWindows.shift();
      events.push(`settled:${windowState.decodedCards[0].key}`);
      return windowState;
    },
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      events.push(`moved:${previousScrollTop}:${direction}`);
    },
  });
  actions.readGalleryScrollState = async () => scrollStates.shift();
  actions.scrollGalleryBy = async (deltaY) => events.push(`wheel:${deltaY}`);

  const observed = await actions.traverseDistinctDecodedGalleryCards(3);

  assert.deepEqual(observed.map((entry) => entry.key), ['album-a', 'album-b', 'album-c']);
  assert.deepEqual(events, [
    'settled:album-a',
    'wheel:420',
    'moved:0:1',
    'settled:album-b',
    'wheel:-420',
    'moved:1200:-1',
    'settled:album-c',
  ]);
});

test('decoded gallery traversal honors its settled-window bound and fails loudly', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  let settledWindowCount = 0;
  const wheelDeltas = [];
  const actions = new GalleryActions({
    async waitForDecodedProductionCardWindow() {
      settledWindowCount += 1;
      return { decodedCards: [{ key: 'same-album', productionSrc: '/cover/same' }] };
    },
    async waitForGalleryScrollMovement() {},
  });
  actions.readGalleryScrollState = async () => ({
    clientHeight: 600,
    maxScrollTop: 1200,
    scrollTop: 0,
  });
  actions.scrollGalleryBy = async (deltaY) => wheelDeltas.push(deltaY);

  await assert.rejects(
    actions.traverseDistinctDecodedGalleryCards(3, { maxSteps: 2 }),
    /Expected 3 distinct decoded gallery cards, observed 1 after 2 settled virtual windows \(max 2\); bottom reverse not reached\./,
  );
  assert.equal(settledWindowCount, 2);
  assert.deepEqual(wheelDeltas, [420]);
});

test('gallery cover scroll-away chooses a direction that moves from either boundary', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { planGalleryScrollAway } = await import(moduleUrl);
  const clampScroll = (scrollTop, deltaY, maxScrollTop) => (
    Math.min(maxScrollTop, Math.max(0, scrollTop + deltaY))
  );

  const fromTop = planGalleryScrollAway({ scrollTop: 0, maxScrollTop: 1200, clientHeight: 600 });
  assert.equal(fromTop.direction, 1);
  assert.ok(fromTop.deltaY > 0);
  assert.ok(clampScroll(0, fromTop.deltaY, 1200) >= fromTop.minimumScrollDelta);
  assert.ok(clampScroll(0, -10000, 1200) < fromTop.minimumScrollDelta,
    'the former fixed upward scroll must fail because it cannot move a gallery already at the top');

  const fromBottom = planGalleryScrollAway({ scrollTop: 1200, maxScrollTop: 1200, clientHeight: 600 });
  assert.equal(fromBottom.direction, -1);
  assert.ok(fromBottom.deltaY < 0);
  assert.ok(1200 - clampScroll(1200, fromBottom.deltaY, 1200) >= fromBottom.minimumScrollDelta);

  const gallery = read('tests/e2e/actions/galleryActions.js');
  const spec = read('tests/e2e/specs/galleryCoverStability.spec.js');
  assert.match(
    spec,
    /waitForSelectedArtistGallery\(ARTIST\);[\s\S]{0,200}waitForCoverSchedulerIdle\(\{ timeout: 30000 \}\);[\s\S]{0,200}await galleryActions\.scrollToAlbumUnderHeading\(ARTIST, ALBUM\);\s*const awayState = await galleryActions\.scrollAlbumAwayFromViewport\(ARTIST, ALBUM\)/,
  );
  assert.doesNotMatch(
    spec,
    /waitForQuery\('\'\);[\s\S]{0,200}waitForAlbumVisibleUnderHeading\(ARTIST, ALBUM\);[\s\S]{0,200}waitForCoverSchedulerIdle/,
  );
  assert.match(spec, /traverseDistinctDecodedGalleryCards\(48/);
  assert.match(spec, /excludeKeys:\s*\[baselineAlbumKey\]/);
  assert.match(spec, /untilCoverEvicted:\s*baseline\.productionSrc/);
  assert.match(spec, /readCoverCacheState\(baseline\.productionSrc\)/);
  assert.match(spec, /expect\(cacheState\.active\)\.toBe\(false\)/);
  assert.match(spec, /expect\(cacheState\.activeCount\)\.toBe\(48\)/);
  assert.match(spec, /waitForCoverSchedulerIdle/);
  assert.match(spec, /isSameAlbumCardHandle\(baselineCardHandle, ALBUM\)/);
  assert.match(spec, /coverTraffic\.requestCount\(baseline\.productionSrc\)/);
  assert.match(spec, /coverTraffic\.responseCount\(baseline\.productionSrc\)/);
  assert.doesNotMatch(spec, /scrollGalleryBy\(-10000\)/);
  assert.match(gallery, /direction: -Number\(awayState\.direction \|\| 1\)/);
  assert.match(gallery, /waitAtBoundary: true/);
});

test('gallery album scroll uses directional wheel input when an attached virtual card stays offscreen', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const targetLookups = [];
  const wheelDeltas = [];
  const movementWaits = [];
  const viewportReads = [];
  const viewportStates = [
    {
      attached: true,
      detached: false,
      intersects: false,
      offscreen: true,
      scrollDirection: 1,
      gallery: { scrollTop: 120, maxScrollTop: 1800 },
    },
    {
      attached: true,
      detached: false,
      intersects: true,
      offscreen: false,
      scrollDirection: 0,
    },
  ];
  const actions = new GalleryActions({
    page: {
      mouse: { wheel: async () => { throw new Error('use the action scroll seam'); } },
    },
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      movementWaits.push([previousScrollTop, direction]);
    },
    sectionByArtistHeading() {
      const targetVersion = targetLookups.length + 1;
      targetLookups.push(targetVersion);
      return {
        getByRole() {
          return {
            first() {
              return {
                async count() { return 1; },
              };
            },
          };
        },
      };
    },
  });
  actions.waitForAlbumVisibleUnderHeading = async () => {};
  actions.readGalleryScrollState = async () => ({
    scrollTop: 120,
    clientHeight: 600,
    maxScrollTop: 1800,
  });
  actions.scrollGalleryBy = async (deltaY) => wheelDeltas.push(deltaY);
  actions.readAlbumGalleryViewportState = async (artistName, albumName) => {
    viewportReads.push([artistName, albumName]);
    return viewportStates.shift();
  };

  await actions.scrollToAlbumUnderHeading('Neal Morse', 'Joseph: Part One - The Dreamer', {
    maxAttempts: 2,
  });

  assert.equal(viewportReads.length, 2);
  assert.deepEqual(viewportReads[1], ['Neal Morse', 'Joseph: Part One - The Dreamer']);
  assert.deepEqual(targetLookups, [1]);
  assert.deepEqual(wheelDeltas, [450]);
  assert.deepEqual(movementWaits, [[120, 1]]);
});

test('gallery target viewport snapshot returns detached immediately without locator waits', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { GalleryPage } = await import(moduleUrl);
  let evaluateAllCalls = 0;
  const neverSettles = () => new Promise(() => {});
  const galleryPage = Object.create(GalleryPage.prototype);
  galleryPage.albumCard = {
    cardsByArtistAndAlbum(artistName, albumName) {
      assert.equal(artistName, 'Metallica');
      assert.equal(albumName, "Kill 'Em All");
      return {
        count: neverSettles,
        boundingBox: neverSettles,
        async evaluateAll(callback, args) {
          evaluateAllCalls += 1;
          return callback([], args);
        },
      };
    },
  };

  let timeoutId;
  try {
    const state = await Promise.race([
      galleryPage.readAlbumGalleryViewportState('Metallica', "Kill 'Em All"),
      new Promise((_, reject) => {
        timeoutId = setTimeout(
          () => reject(new Error('Atomic detached viewport snapshot waited on a locator.')),
          100,
        );
      }),
    ]);
    assert.deepEqual(state, {
      attached: false,
      detached: true,
      intersects: false,
      offscreen: true,
      scrollDirection: 0,
    });
    assert.equal(evaluateAllCalls, 1);
  } finally {
    clearTimeout(timeoutId);
  }
});

test('gallery target viewport snapshot measures attached card and stable gallery bounds atomically', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { GalleryPage } = await import(moduleUrl);
  class FakeElement {
    constructor(bounds) {
      this.bounds = bounds;
    }

    getBoundingClientRect() {
      return this.bounds;
    }
  }
  const gallery = new FakeElement({
    left: 0,
    top: 0,
    right: 600,
    bottom: 500,
    width: 600,
    height: 500,
  });
  Object.assign(gallery, { scrollTop: 240, clientHeight: 500, scrollHeight: 1800 });
  const card = new FakeElement({
    left: 40,
    top: 80,
    right: 280,
    bottom: 400,
    width: 240,
    height: 320,
  });
  const originalDocument = globalThis.document;
  const originalHTMLElement = globalThis.HTMLElement;
  let evaluateAllCalls = 0;
  const galleryPage = Object.create(GalleryPage.prototype);
  galleryPage.albumCard = {
    cardsByArtistAndAlbum() {
      return {
        async evaluateAll(callback, args) {
          evaluateAllCalls += 1;
          return callback([card], args);
        },
      };
    },
  };
  globalThis.HTMLElement = FakeElement;
  globalThis.document = {
    querySelector(selector) {
      assert.equal(selector, '#albums-scroll');
      return gallery;
    },
  };

  try {
    assert.deepEqual(
      await galleryPage.readAlbumGalleryViewportState('Metallica', "Kill 'Em All"),
      {
        attached: true,
        detached: false,
        intersects: true,
        offscreen: false,
        scrollDirection: 0,
        gallery: { scrollTop: 240, maxScrollTop: 1300 },
      },
    );
    assert.equal(evaluateAllCalls, 1);
  } finally {
    if (originalDocument === undefined) delete globalThis.document;
    else globalThis.document = originalDocument;
    if (originalHTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = originalHTMLElement;
  }

  const pom = read('tests/e2e/poms/galleryPage.js');
  const actions = read('tests/e2e/actions/galleryActions.js');
  assert.match(
    pom,
    /const cards = year[\s\S]*cardByIdentity\(artistName, albumName, year\)[\s\S]*cardsByArtistAndAlbum\(artistName, albumName\)[\s\S]*const targets = detailsAction \? cards\.locator\(this\.albumCard\.detailsButtonWithinCardSelector\) : cards;[\s\S]*return targets\.evaluateAll/,
  );
  assert.match(
    actions,
    /galleryPage\.readAlbumGalleryViewportState\(artistName, albumName, options\)/,
  );
});

test('gallery album scroll accepts a target that intersects after the final attached-card wheel step', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const wheelDeltas = [];
  const movementWaits = [];
  let targetLookups = 0;
  let viewportReads = 0;
  const actions = new GalleryActions({
    readModeledAlbumDirection: async () => 0,
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      movementWaits.push([previousScrollTop, direction]);
    },
    sectionByArtistHeading() {
      targetLookups += 1;
      return {
        getByRole() {
          return {
            first() {
              return {
                async count() { return targetLookups === 16 ? 1 : 0; },
              };
            },
          };
        },
      };
    },
  });
  actions.readGalleryScrollState = async () => ({
    scrollTop: 1000,
    clientHeight: 736,
    maxScrollTop: 100000,
  });
  actions.scrollGalleryBy = async (deltaY) => wheelDeltas.push(deltaY);
  actions.readAlbumGalleryViewportState = async () => {
    viewportReads += 1;
    if (viewportReads === 1) {
      return {
        attached: true,
        detached: false,
        intersects: false,
        offscreen: true,
        scrollDirection: -1,
        gallery: { scrollTop: 1000, maxScrollTop: 100000 },
      };
    }
    return {
      attached: true,
      detached: false,
      intersects: true,
      offscreen: false,
      scrollDirection: 0,
    };
  };

  await actions.scrollToAlbumUnderHeading('Mastodon', 'Crack The Skye', {
    maxAttempts: 16,
  });

  assert.equal(targetLookups, 16);
  assert.equal(viewportReads, 2);
  assert.deepEqual(wheelDeltas, [
    ...Array.from({ length: 15 }, () => 552),
    -552,
  ]);
  assert.deepEqual(movementWaits, [
    ...Array.from({ length: 15 }, () => [1000, 1]),
    [1000, -1],
  ]);
});

test('gallery album scroll observes an exact target after the final explicit wheel action', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const wheelDeltas = [];
  const movementWaits = [];
  let scrollTop = 0;
  let targetLookups = 0;
  const actions = new GalleryActions({
    readModeledAlbumDirection: async () => 0,
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      movementWaits.push([previousScrollTop, direction]);
    },
    sectionByArtistHeading() {
      targetLookups += 1;
      return {
        getByRole(role, options) {
          assert.equal(role, 'button');
          assert.deepEqual(options, { name: 'Crack The Skye', exact: true });
          return {
            first() {
              return {
                async count() { return targetLookups === 3 ? 1 : 0; },
              };
            },
          };
        },
      };
    },
  });
  actions.readGalleryScrollState = async () => ({
    scrollTop,
    clientHeight: 600,
    maxScrollTop: 9000,
  });
  actions.scrollGalleryBy = async (deltaY) => {
    wheelDeltas.push(deltaY);
    scrollTop += deltaY;
  };
  actions.readAlbumGalleryViewportState = async () => ({
    attached: true,
    detached: false,
    intersects: true,
    offscreen: false,
    scrollDirection: 0,
  });

  await actions.scrollToAlbumUnderHeading('Mastodon', 'Crack The Skye', {
    maxAttempts: 2,
  });

  assert.equal(targetLookups, 3);
  assert.deepEqual(wheelDeltas, [450, 450]);
  assert.deepEqual(movementWaits, [[0, 1], [450, 1]]);
});

test('gallery album scroll reaches an exact target beyond sixteen virtual windows', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const wheelDeltas = [];
  const movementWaits = [];
  let scrollTop = 0;
  let targetLookups = 0;
  const actions = new GalleryActions({
    readModeledAlbumDirection: async () => 0,
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      movementWaits.push([previousScrollTop, direction]);
      assert.ok(scrollTop > previousScrollTop);
    },
    sectionByArtistHeading() {
      targetLookups += 1;
      return {
        getByRole(role, options) {
          assert.equal(role, 'button');
          assert.deepEqual(options, { name: 'Crack The Skye', exact: true });
          return {
            first() {
              return {
                async count() { return targetLookups >= 18 ? 1 : 0; },
              };
            },
          };
        },
      };
    },
  });
  actions.readGalleryScrollState = async () => ({
    scrollTop,
    clientHeight: 600,
    maxScrollTop: 9000,
  });
  actions.scrollGalleryBy = async (deltaY) => {
    wheelDeltas.push(deltaY);
    scrollTop = Math.min(9000, scrollTop + deltaY);
  };
  actions.readAlbumGalleryViewportState = async () => ({
    attached: true,
    detached: false,
    intersects: true,
    offscreen: false,
    scrollDirection: 0,
  });

  await actions.scrollToAlbumUnderHeading('Mastodon', 'Crack The Skye');

  assert.equal(targetLookups, 18);
  assert.deepEqual(wheelDeltas, Array.from({ length: 17 }, () => 450));
  assert.deepEqual(
    movementWaits,
    Array.from({ length: 17 }, (_, index) => [index * 450, 1]),
  );
});

test('gallery album scroll stops after exhausting the measured scroll boundary', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const wheelDeltas = [];
  const movementWaits = [];
  let scrollTop = 0;
  let targetLookups = 0;
  const actions = new GalleryActions({
    readModeledAlbumDirection: async () => 0,
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      movementWaits.push([previousScrollTop, direction]);
      assert.ok(scrollTop > previousScrollTop);
    },
    sectionByArtistHeading() {
      targetLookups += 1;
      return {
        getByRole() {
          return { first: () => ({ async count() { return 0; } }) };
        },
      };
    },
  });
  actions.readGalleryScrollState = async () => ({
    scrollTop,
    clientHeight: 600,
    maxScrollTop: 1350,
  });
  actions.scrollGalleryBy = async (deltaY) => {
    wheelDeltas.push(deltaY);
    scrollTop = Math.min(1350, scrollTop + deltaY);
  };

  await assert.rejects(
    actions.scrollToAlbumUnderHeading('Missing Artist', 'Missing Album'),
    /after scrolling the gallery/,
  );

  assert.deepEqual(wheelDeltas, [450, 450, 450]);
  assert.deepEqual(movementWaits, [[0, 1], [450, 1], [900, 1]]);
  assert.equal(targetLookups, 4, 'the helper re-queries after the final settled wheel before testing the boundary');
  assert.equal(scrollTop, 1350);
});

test('gallery album scroll judges the boundary on the geometry the target was measured against', async () => {
  // FTC-ARTIST-FAMILY-019: the target was measured above the viewport before the virtual grid reset the
  // new artist's gallery to the top; a scroll read after the reset said "at the top" and the helper
  // failed after 0 scroll actions instead of following the target.
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const wheelDeltas = [];
  const movementWaits = [];
  const viewportStates = [
    { attached: true, detached: false, intersects: false, offscreen: true, scrollDirection: -1,
      gallery: { scrollTop: 750, maxScrollTop: 750 } },
    { attached: true, detached: false, intersects: false, offscreen: true, scrollDirection: 1,
      gallery: { scrollTop: 0, maxScrollTop: 750 } },
    { attached: true, detached: false, intersects: false, offscreen: true, scrollDirection: 1,
      gallery: { scrollTop: 0, maxScrollTop: 750 } },
    { attached: true, detached: false, intersects: true, offscreen: false, scrollDirection: 0,
      gallery: { scrollTop: 450, maxScrollTop: 750 } },
  ];
  let scrollTop = 0;
  const actions = new GalleryActions({
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      movementWaits.push([previousScrollTop, direction]);
    },
    sectionByArtistHeading() {
      return { getByRole: () => ({ first: () => ({ async count() { return 1; } }) }) };
    },
  });
  actions.readGalleryScrollState = async () => ({ scrollTop, clientHeight: 600, maxScrollTop: 750 });
  actions.scrollGalleryBy = async (deltaY) => {
    wheelDeltas.push(deltaY);
    scrollTop = Math.max(0, Math.min(750, scrollTop + deltaY));
  };
  actions.readAlbumGalleryViewportState = async () => viewportStates.shift();

  await actions.scrollToAlbumUnderHeading('Control Signal Partner', 'Control Partner Solo');

  assert.equal(viewportStates.length, 0);
  assert.deepEqual(wheelDeltas, [-450, 450]);
  assert.deepEqual(movementWaits, [[0, -1], [0, 1]]);
});

test('gallery album scroll fails after bounded attempts while an attached target stays non-intersecting', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const wheelDeltas = [];
  let viewportReads = 0;
  const target = {
    async count() { return 1; },
  };
  const actions = new GalleryActions({
    async waitForGalleryScrollMovement() {},
    sectionByArtistHeading() {
      return { getByRole: () => ({ first: () => target }) };
    },
  });
  actions.waitForAlbumVisibleUnderHeading = async () => {};
  actions.readGalleryScrollState = async () => ({
    scrollTop: 120,
    clientHeight: 600,
    maxScrollTop: 1800,
  });
  actions.scrollGalleryBy = async (deltaY) => wheelDeltas.push(deltaY);
  actions.readAlbumGalleryViewportState = async () => {
    viewportReads += 1;
    return {
      attached: true,
      detached: false,
      intersects: false,
      offscreen: true,
      scrollDirection: 1,
      gallery: { scrollTop: 120, maxScrollTop: 1800 },
    };
  };

  await assert.rejects(actions.scrollToAlbumUnderHeading(
    'Neal Morse',
    'Joseph: Part One - The Dreamer',
    { maxAttempts: 2 },
  ));
  assert.deepEqual(wheelDeltas, [450, 450]);
  assert.equal(viewportReads, 5, 'the helper observes the exact target once more after the final wheel action');
});

test('exact album selection delegates one retrying Playwright click to the identity-card POM', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const selected = [];
  const scrolled = [];
  const actions = new GalleryActions({
    albumCard: {
      async clickDetailsByIdentity(artist, album, year) {
        selected.push([artist, album, year]);
      },
    },
  });
  actions.scrollToAlbumUnderHeading = async (...args) => scrolled.push(args);

  const identity = await actions.selectAlbumDetailsByIdentity({
    artist: 'Mastodon',
    album: 'Crack The Skye',
    year: '2009',
  });

  assert.deepEqual(selected, [['Mastodon', 'Crack The Skye', '2009']]);
  assert.deepEqual(scrolled, [[
    'Mastodon',
    'Crack The Skye',
    { year: '2009', detailsAction: true },
  ]]);
  assert.deepEqual(identity, {
    artist: 'Mastodon',
    album: 'Crack The Skye',
    year: '2009',
  });

  const albumCard = read('tests/e2e/poms/albumCard.js');
  assert.match(
    albumCard,
    /clickDetailsByIdentity\(artistName, albumName, year\)[\s\S]*?const card = this\.cardByIdentity\(artistName, albumName, year\);[\s\S]*?card\.locator\(this\.detailsButtonWithinCardSelector\)\.click\(\)/,
  );
});

test('exact album payload selection retries a swallowed click when prewarming starts the request', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const pageEvents = new EventEmitter();
  const requestKey = 'fixture-mastodon-crack-the-skye-2009';
  let clickCount = 0;
  let modalOpen = false;
  const request = {
    method: () => 'GET',
    url: () => `http://127.0.0.1:8000/album-details?album_key=${requestKey}`,
  };
  const response = {
    request() {
      return request;
    },
    url() {
      return `http://127.0.0.1:8000/album-details?album_key=${requestKey}`;
    },
    async json() {
      return {
        ok: true,
        album: {
          album_artist: 'Mastodon',
          name: 'Crack The Skye',
          year: '2009',
        },
      };
    },
    ok() { return true; },
    status() { return 200; },
  };
  const actions = new GalleryActions({
    page: {
      on: pageEvents.on.bind(pageEvents),
      off: pageEvents.off.bind(pageEvents),
      request: {
        async get() {
          throw new Error('The observed production response should be used.');
        },
      },
    },
    albumCard: {
      async readRequestKeyByIdentity() { return requestKey; },
      async clickDetailsByIdentity() {
        clickCount += 1;
        if (clickCount === 1) {
          pageEvents.emit('request', request);
          pageEvents.emit('response', response);
        }
        if (clickCount === 2) modalOpen = true;
      },
      async isOpenDetailsIdentity() {
        return modalOpen;
      },
      async waitForOpenDetailsIdentity() {
        assert.equal(clickCount, 2, 'a matching prewarm request must not disguise the swallowed click');
      },
    },
  });
  actions.scrollToAlbumUnderHeading = async () => {};

  const opened = await actions.selectAlbumDetailsByIdentityAndReadPayload({
    artist: 'Mastodon',
    album: 'Crack The Skye',
    year: '2009',
  }, { timeout: 1000 });

  assert.equal(clickCount, 2);
  assert.equal(opened.album.name, 'Crack The Skye');
  assert.equal(pageEvents.listenerCount('request'), 0);
  assert.equal(pageEvents.listenerCount('response'), 0);
});

test('gallery return continues in the measured opposite direction after row-height reconciliation', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  const wheelDeltas = [];
  const targetLookups = [];
  let targetCountCalls = 0;
  const target = {
    async count() {
      targetCountCalls += 1;
      return targetCountCalls >= 3 ? 1 : 0;
    },
    async scrollIntoViewIfNeeded() {},
  };
  const actions = new GalleryActions({
    async waitForGalleryScrollMovement() {},
    sectionByArtistHeading(artistName) {
      return {
        getByRole(role, options) {
          targetLookups.push({ artistName, role, options });
          return { first: () => target };
        },
      };
    },
  });
  const scrollStates = [
    { scrollTop: 600, maxScrollTop: 1200, clientHeight: 640 },
    { scrollTop: 120, maxScrollTop: 1200, clientHeight: 640 },
  ];
  actions.readGalleryScrollState = async () => scrollStates.shift();
  actions.scrollGalleryBy = async (deltaY) => wheelDeltas.push(deltaY);
  actions.waitForAlbumVisibleUnderHeading = async () => {};
  actions.readAlbumGalleryViewportState = async () => ({
    attached: true,
    detached: false,
    intersects: true,
    offscreen: false,
  });

  await actions.scrollToAlbumUnderHeading('Neal Morse', 'Joseph: Part One - The Dreamer', {
    direction: -1,
  });

  assert.deepEqual(wheelDeltas, [-480, -480]);
  assert.ok(wheelDeltas.every((deltaY) => deltaY < 0));
  assert.deepEqual(targetLookups[0], {
    artistName: 'Neal Morse',
    role: 'button',
    options: { name: 'Joseph: Part One - The Dreamer', exact: true },
  });
});

test('gallery return waits at the real boundary for delayed virtual-card reattachment', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  let attached = false;
  let boundaryWaits = 0;
  const target = {
    async count() {
      return attached ? 1 : 0;
    },
  };
  const actions = new GalleryActions({
    async readAlbumTargetState() {
      return {
        activeRequestUrl: '/view-data',
        attachedMatch: false,
        busy: true,
        canonicalApplied: false,
        canonicalMatch: false,
        canonicalQuery: '',
        expectedAlbum: 'Joseph: Part One - The Dreamer',
        expectedArtist: 'Neal Morse',
        expectedQuery: '',
        inputQuery: '',
        locationQuery: '',
        pendingViewTransition: true,
        startupHydrating: false,
      };
    },
    sectionByArtistHeading() {
      return {
        getByRole() {
          return { first: () => target };
        },
      };
    },
  });
  actions.readGalleryScrollState = async () => ({
    scrollTop: 0,
    maxScrollTop: 1200,
    clientHeight: 640,
  });
  actions.waitForAlbumVisibleUnderHeading = async () => {
    boundaryWaits += 1;
    attached = true;
  };
  actions.readAlbumGalleryViewportState = async () => ({
    attached: true,
    detached: false,
    intersects: true,
    offscreen: false,
  });

  await actions.scrollToAlbumUnderHeading('Neal Morse', 'Joseph: Part One - The Dreamer', {
    direction: -1,
    waitAtBoundary: true,
  });

  assert.equal(boundaryWaits, 1, 'the boundary wait reattaches the card before the next viewport check');
});

test('gallery traversal reverses from a settled virtual boundary instead of polling without yield', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href;
  const { GalleryActions } = await import(moduleUrl);
  let scrollTop = 1200;
  let reversed = false;
  const wheelDeltas = [];
  const target = {
    async count() {
      return reversed ? 1 : 0;
    },
  };
  const actions = new GalleryActions({
    readModeledAlbumDirection: async () => 0,
    async readAlbumTargetState() {
      return {
        activeLoader: false,
        activeRequestUrl: '',
        attachedMatch: false,
        busy: false,
        canonicalApplied: true,
        canonicalMatch: true,
        canonicalQuery: '',
        expectedAlbum: 'Sparse Album Edit Fixture',
        expectedArtist: 'E2E Rarity Artist',
        expectedQuery: '',
        inputQuery: '',
        locationQuery: '',
        pendingViewTransition: false,
        startupHydrating: false,
      };
    },
    async waitForGalleryScrollMovement(previousScrollTop, direction) {
      assert.equal(previousScrollTop, 1200);
      assert.equal(direction, -1);
    },
    sectionByArtistHeading() {
      return {
        getByRole() {
          return { first: () => target };
        },
      };
    },
  });
  actions.waitForAlbumVisibleUnderHeading = async () => {
    assert.fail('A settled detached virtual card must yield by reversing gallery traversal.');
  };
  actions.readGalleryScrollState = async () => ({
    scrollTop,
    maxScrollTop: 1200,
    clientHeight: 640,
  });
  actions.scrollGalleryBy = async (deltaY) => {
    wheelDeltas.push(deltaY);
    scrollTop += deltaY;
    reversed = true;
  };
  actions.readAlbumGalleryViewportState = async () => ({
    attached: true,
    detached: false,
    intersects: true,
    offscreen: false,
    scrollDirection: 0,
  });

  await actions.scrollToAlbumUnderHeading(
    'E2E Rarity Artist',
    'Sparse Album Edit Fixture',
    { waitAtBoundary: true },
  );

  assert.deepEqual(wheelDeltas, [-480]);
});

test('search readiness waits for the committed URL query and completed view request', () => {
  const search = read('tests/e2e/actions/searchToolbarActions.js');
  const searchPom = read('tests/e2e/poms/searchToolbar.js');
  const gallery = read('tests/e2e/actions/galleryActions.js');
  const galleryPom = read('tests/e2e/poms/galleryPage.js');

  assert.match(search, /waitForQuerySettled\(expectedQuery, options\)/);
  assert.doesNotMatch(search, /globalThis\.appState/);
  assert.match(searchPom, /searchParams\.get\('q'\)/);
  assert.match(searchPom, /const timeout = Number\(options\.timeout \|\| 30000\)/);
  assert.match(searchPom, /const initialObservation = this\.productionViewObserver\.read\(\)/);
  assert.match(searchPom, /if \(initiallyBusy\) \{[\s\S]*?continue;/);
  assert.match(searchPom, /await Promise\.all\(\[/);
  assert.match(searchPom, /const finalObservation = this\.productionViewObserver\.read\(\)/);
  assert.match(searchPom, /finalObservation\.stateRevision !== initialObservation\.stateRevision/);
  assert.match(searchPom, /!hasStableDomEvidence\(/);
  assert.match(searchPom, /activeRequestCount: busy \? Math\.max\(1, finalObservation\.activeRequestCount\) : 0/);
  assert.match(searchPom, /lastObservedState\.activeRequestCount === 0/);
  assert.match(searchPom, /lastObservedState\.pendingPayloadReadCount === 0/);
  assert.match(searchPom, /canonicalQuery === expected/);
  assert.match(searchPom, /lastObservedState\.canonicalApplied/);
  assert.match(searchPom, /canonicalSurface === 'home'/);
  assert.match(searchPom, /canonicalSidebarArtists/);
  assert.match(searchPom, /hasAppliedCanonicalArtistSurface\(/);
  assert.match(searchPom, /!lastObservedState\.activeLoader/);
  assert.match(galleryPom, /!hasStableDomEvidence\(/);
  assert.match(galleryPom, /attachedMatch: finalAttachedMatch/);
  assert.match(galleryPom, /payloadPresent: payloadObserved/);
  assert.match(gallery, /waitForGalleryScrollAtStart/);
  assert.match(gallery, /galleryScroll\.scrollTop <= 2/);
});

test('the long cover notification lifecycle owns enough CI budget to reach cancellation', () => {
  const coverLookup = read('tests/e2e/specs/coverLookup.spec.js');
  const scenarioStart = coverLookup.indexOf(
    "test('FTC-COVERS-007 bulk clear removes chosen covers and preserves unresolved work'",
  );
  const nextScenario = coverLookup.indexOf('\ntest(', scenarioStart + 1);
  const scenario = coverLookup.slice(scenarioStart, nextScenario);

  assert.match(scenario, /testInfo\.setTimeout\(240000\)/);
});

test('the rating authority scan lifecycle owns enough CI budget for queued cover refresh work', () => {
  const albumRatings = read('tests/e2e/specs/albumRatings.spec.js');
  const scenarioStart = albumRatings.indexOf(
    "test('FTC-ALBUM-TASTE-013 keeps app ratings authoritative while the scan seeds missing ratings'",
  );
  const scenario = albumRatings.slice(scenarioStart);

  assert.match(scenario, /testInfo\.setTimeout\(240000\)/);
});

test('track modal cover readiness rejects loading placeholders and requires a final visible state', () => {
  const trackModal = read('tests/e2e/actions/trackModalActions.js');

  assert.match(trackModal, /naturalWidth\s*>\s*0/);
  assert.match(trackModal, /getBoundingClientRect\(\)\.width\s*>\s*0/);
  const readSummary = trackModal.slice(trackModal.indexOf('  async readSummary() {'), trackModal.indexOf('  async waitForLoadedSummary('));
  // One page read answers for the cover and its placeholder; track-modal-actions.test.js proves what it reports.
  assert.equal(readSummary.match(/\.evaluate\(/g)?.length, 1);
  assert.doesNotMatch(readSummary, /evaluateAll|(?:coverPlaceholder|missingArtbox)\.(?:isVisible|getAttribute)/);
  assert.match(trackModal, /coverPlaceholder\.getAttribute\('data-album-artbox-state'\)\s*===\s*'empty'/, 'the load wait accepts only an empty box');
  assert.doesNotMatch(trackModal, /return coverLoaded \|\| coverPlaceholderVisible/);
});

test('cover notification text selection retries only the atomic connected-node geometry probe', () => {
  const coverLookup = read('tests/e2e/actions/coverLookupActions.js');
  const selectionAction = coverLookup.match(
    /async dragSelectTaskTitleWithoutOpeningModal[\s\S]*?\n  async readTaskElapsed/,
  )?.[0] || '';

  assert.match(selectionAction, /expect\.poll\(async \(\) =>/);
  assert.match(selectionAction, /if \(!element\.isConnected\) return \[\]/);
  assert.match(selectionAction, /createTreeWalker\(element, NodeFilter\.SHOW_TEXT\)/);
  assert.match(selectionAction, /firstCharacterRange\.setStart\(textNode, firstTextStart\)/);
  assert.match(selectionAction, /firstCharacterRange\.getBoundingClientRect\(\)/);
  assert.match(selectionAction, /return \[firstCharacterRect, lastCharacterRect\]/);
  assert.doesNotMatch(selectionAction, /selectNodeContents\(element\)/);
  assert.match(selectionAction, /page\.mouse\.down\(\)/);
  assert.match(selectionAction, /page\.mouse\.up\(\)/);
  assert.doesNotMatch(selectionAction, /element\.click\(|dispatchEvent|selection\.addRange/);
});

test('cover lookup records decoded candidate readiness before response hashing', () => {
  const performanceSpec = read('tests/e2e/syntheticLargeLibrary/coverLookupPerformance.spec.js');
  const decodeReadyIndex = performanceSpec.indexOf(
    'await coverLookupActions.waitForRemoteCandidateDecoded(readyCandidate.id);',
  );
  const timingIndex = performanceSpec.indexOf(
    'candidateReadyMs = performance.now() - lookupStartedAt;',
  );
  const hashEvidenceIndex = performanceSpec.indexOf(
    'await coverLookupActions.readRemoteCandidateEvidence(readyCandidate.id);',
  );

  assert.notEqual(decodeReadyIndex, -1, 'candidate readiness must wait for displayed decode');
  assert.ok(timingIndex > decodeReadyIndex, 'timing must follow displayed decode');
  assert.ok(hashEvidenceIndex > timingIndex, 'response hashing must stay outside readiness timing');
});

test('cover lookup hashes only decoded visible currentSrc response evidence', () => {
  const coverLookup = read('tests/e2e/actions/coverLookupActions.js');

  assert.match(coverLookup, /expect\(image,[\s\S]*?\)\.toHaveCount\(1, \{ timeout \}\)/);
  assert.doesNotMatch(coverLookup, /if \(!\(await image\.count\(\)\)\) return/);
  assert.match(coverLookup, /expect\(image,[^;]*\)\.toBeVisible\(\{ timeout \}\)/);
  assert.match(coverLookup, /element\.complete\s*&&\s*element\.naturalWidth\s*>\s*0/);
  assert.match(coverLookup, /currentSrc:/);
  assert.match(coverLookup, /hasAttribute\('data-cover-visual-state'\)/);
  assert.match(coverLookup, /visualState[\s\S]*=== 'ready'/);
  assert.match(coverLookup, /imageResponseEvidence\.get\(src\)/);
  assert.match(coverLookup, /sourceUrl\.protocol !== 'blob:'/);
  assert.match(coverLookup, /sourceUrl\.origin !== location\.origin/);
  assert.match(coverLookup, /fetch\(expected\.currentSrc, \{ mode: 'same-origin' \}\)/);
  assert.doesNotMatch(coverLookup, /fetch\((?:src|displayedSource|productionSrc)/);
});

test('cover lookup decode readiness wakes on image load without polling delay', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href;
  const { waitForDisplayedImageDecode } = await import(moduleUrl);
  const originalImageElement = globalThis.HTMLImageElement;
  class FakeImageElement extends EventTarget {
    constructor() {
      super();
      this.complete = false;
      this.naturalWidth = 0;
      this.naturalHeight = 0;
      this.currentSrc = 'http://127.0.0.1:4173/cover.jpg';
      this.decodeCalls = 0;
    }

    async decode() {
      this.decodeCalls += 1;
    }

    getAttribute() {
      return '';
    }

    hasAttribute() {
      return false;
    }

    getBoundingClientRect() {
      return { width: 240, height: 240 };
    }
  }
  globalThis.HTMLImageElement = FakeImageElement;
  try {
    const image = new FakeImageElement();
    const readiness = waitForDisplayedImageDecode(image);
    image.complete = true;
    image.naturalWidth = 480;
    image.naturalHeight = 480;
    image.dispatchEvent(new Event('load'));

    const state = await readiness;

    assert.equal(image.decodeCalls, 1);
    assert.equal(state.complete, true);
    assert.equal(state.naturalWidth, 480);
    assert.equal(state.width, 240);
  } finally {
    if (originalImageElement === undefined) delete globalThis.HTMLImageElement;
    else globalThis.HTMLImageElement = originalImageElement;
  }
});

test('cover lookup decode readiness waits for a deferred image source', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href;
  const { waitForDisplayedImageDecode } = await import(moduleUrl);
  const originalImageElement = globalThis.HTMLImageElement;
  class FakeImageElement extends EventTarget {
    constructor() {
      super();
      this.complete = true;
      this.naturalWidth = 0;
      this.naturalHeight = 0;
      this.currentSrc = '';
      this.attributes = new Map([['data-cover-lookup-deferred-src', '/cover.jpg']]);
    }

    async decode() {}

    getAttribute(name) {
      return this.attributes.get(name) || '';
    }

    hasAttribute(name) {
      return this.attributes.has(name);
    }

    getBoundingClientRect() {
      return { width: 240, height: 240 };
    }
  }
  globalThis.HTMLImageElement = FakeImageElement;
  try {
    const image = new FakeImageElement();
    const readiness = waitForDisplayedImageDecode(image);
    image.attributes.delete('data-cover-lookup-deferred-src');
    image.currentSrc = 'http://127.0.0.1:4173/cover.jpg';
    image.naturalWidth = 480;
    image.naturalHeight = 480;
    image.dispatchEvent(new Event('load'));

    const state = await readiness;
    assert.equal(state.currentSrc, image.currentSrc);
    assert.equal(state.naturalWidth, 480);
  } finally {
    if (originalImageElement === undefined) delete globalThis.HTMLImageElement;
    else globalThis.HTMLImageElement = originalImageElement;
  }
});

test('cover lookup rejects a pending gallery blob transition before hashing response evidence', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href;
  const { isDisplayedImageEvidenceReady } = await import(moduleUrl);
  const decodedBlobState = {
    currentSrc: 'blob:http://127.0.0.1:4173/stale-cover',
    productionSrc: '/cover?path=fixture%2Fcover.jpg&v=new-revision',
    complete: true,
    naturalWidth: 480,
    width: 240,
    height: 240,
    hasVisualState: true,
  };

  assert.equal(
    isDisplayedImageEvidenceReady({ ...decodedBlobState, visualState: 'pending' }),
    false,
    'a decoded stale blob must not satisfy evidence after the production URL advances',
  );
  assert.equal(
    isDisplayedImageEvidenceReady({ ...decodedBlobState, visualState: 'ready' }),
    true,
    'the runtime ready state ties the displayed blob to the completed production request',
  );
  assert.equal(
    isDisplayedImageEvidenceReady({
      ...decodedBlobState,
      hasVisualState: false,
      visualState: '',
    }),
    true,
    'non-gallery images without the gallery visual-state contract remain measurable',
  );
});

test('cover lookup measures exact no-size production cover bytes through the action layer', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const page = new EventEmitter();
  const body = Buffer.from('exact full-size selected cover bytes');
  const requested = [];
  page.url = () => 'http://127.0.0.1:4173/?surface=albums';
  page.context = () => ({
    async cookies() {
      return [{
        name: '__Host-album_haven_session',
        value: 'cover-session',
        domain: '127.0.0.1',
        path: '/',
      }];
    },
  });
  page.request = {
    async get(url, options) {
      requested.push({ url, options });
      return {
        ok: () => true,
        status: () => 200,
        body: async () => body,
      };
    },
  };
  const reference = 'CrackTheSkyeReference0';
  const actions = new CoverLookupActions({ page }, {
    coverReferences: {
      coverReferenceForPath: async (coverPath) => (coverPath === 'Mastodon/Crack The Skye/cover.jpg' ? reference : ''),
      coverPathForReference: async (named) => (named === reference ? 'Mastodon/Crack The Skye/cover.jpg' : ''),
    },
  });

  const evidence = await actions.readFullSizeCoverEvidence({
    coverPath: 'Mastodon/Crack The Skye/cover.jpg',
    coverRevision: 'A'.repeat(64),
    label: 'persisted canonical cover',
  });

  assert.equal(requested.length, 1);
  const requestedUrl = new URL(requested[0].url);
  assert.equal(requestedUrl.pathname, `/cover/${reference}`);
  assert.equal(requestedUrl.searchParams.get('v'), 'A'.repeat(64));
  assert.equal(requestedUrl.searchParams.has('size'), false);
  assert.deepEqual(requested[0].options, {
    headers: {
      Accept: 'image/*',
      Cookie: '__Host-album_haven_session=cover-session',
      Connection: 'close',
    },
  });
  assert.deepEqual(evidence, {
    src: requestedUrl.toString(),
    coverPath: 'Mastodon/Crack The Skye/cover.jpg',
    coverRevision: 'A'.repeat(64),
    sha256: createHash('sha256').update(body).digest('hex').toUpperCase(),
  });
  await assert.rejects(
    actions.readFullSizeCoverEvidence({
      source: `/cover/${reference}?size=480`,
      label: 'resized candidate',
    }),
    /cannot use a resized cover variant/,
  );
});

test('cover lookup records same-origin cover response evidence loaded through fetch', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({ page });
  const responseUrl = 'http://127.0.0.1:4173/cover/fixtureCoverReference0?size=480';
  const body = Buffer.from('selected local cover bytes');

  page.emit('response', {
    request: () => ({ resourceType: () => 'fetch' }),
    url: () => responseUrl,
    finished: async () => null,
    ok: () => true,
    status: () => 200,
    body: async () => body,
  });

  const pendingEvidence = actions.imageResponseEvidence.get(responseUrl);
  assert.ok(pendingEvidence, 'fetch-loaded /cover responses must remain available as displayed-image evidence');
  const evidence = await pendingEvidence;
  assert.equal(evidence.error, null);
  assert.deepEqual(evidence.value, {
    src: responseUrl,
    sha256: createHash('sha256').update(body).digest('hex').toUpperCase(),
  });
});

test('cover lookup drawer actions use product state and the explicit close control', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const events = [];
  let drawerOpen = false;
  const actions = new CoverLookupActions({
    page,
    async isDrawerOpen() { return drawerOpen; },
    drawerButton: {
      async click() {
        events.push('open-control');
        drawerOpen = true;
      },
    },
    drawerCloseButton: {
      async click() {
        events.push('close-control');
        drawerOpen = false;
      },
    },
    async waitForDrawerState(expectedOpen) {
      events.push(expectedOpen ? 'wait-open' : 'wait-closed');
      assert.equal(drawerOpen, expectedOpen);
    },
  });

  await actions.closeDrawer();
  await actions.openDrawer();
  await actions.openDrawer();
  await actions.closeDrawer();

  assert.deepEqual(events, ['open-control', 'wait-open', 'close-control', 'wait-closed']);
  const pom = read('tests/e2e/poms/coverLookup.js');
  assert.match(pom, /drawer\.hidden/);
  assert.match(pom, /classList\.contains\('is-open'\)/);
});

test('cover lookup results readiness waits for initial gallery placeholders but not pasted-image work', async () => {
  const moduleUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js'),
  ).href;
  const { CoverLookupActions } = await import(moduleUrl);
  const { CoverLookup } = await import(pathToFileURL(
    path.join(repoRoot, 'tests/e2e/poms/coverLookup.js'),
  ).href);
  const initialGalleryLoadingSelector = Object.getOwnPropertyDescriptor(
    CoverLookup.prototype,
    'initialGalleryLoadingSelector',
  ).get.call({});
  assert.equal(
    initialGalleryLoadingSelector,
    '#cover-lookup-modal-body .cover-lookup-gallery-resolving, #cover-lookup-modal-body [data-cover-lookup-loading-section]:not([data-cover-lookup-loading-section="pasted"])',
  );
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';

  const originalDocument = globalThis.document;
  const originalHTMLElement = globalThis.HTMLElement;
  const originalHTMLTextAreaElement = globalThis.HTMLTextAreaElement;
  const originalHTMLButtonElement = globalThis.HTMLButtonElement;
  class TestElement {}
  class TestTextAreaElement extends TestElement {}
  class TestButtonElement extends TestElement {}
  const modal = Object.assign(new TestElement(), { hidden: false });
  const subtitle = Object.assign(new TestElement(), { textContent: 'Album' });
  const manualInput = new TestTextAreaElement();
  const manualExtractButton = new TestButtonElement();
  let loadingSection = 'remote';
  const observed = [];

  globalThis.HTMLElement = TestElement;
  globalThis.HTMLTextAreaElement = TestTextAreaElement;
  globalThis.HTMLButtonElement = TestButtonElement;
  globalThis.document = {
    querySelector(selector) {
      if (selector === '#cover-lookup-modal') return modal;
      if (selector === '#cover-lookup-modal-subtitle') return subtitle;
      if (selector === '#cover-lookup-pasted-urls') return manualInput;
      if (selector === '[data-add-cover-lookup-remote="1"]') return manualExtractButton;
      if (selector === initialGalleryLoadingSelector) {
        return loadingSection === 'pasted' || loadingSection === '' ? null : new TestElement();
      }
      return null;
    },
  };

  try {
    const actions = new CoverLookupActions({
      page,
      modalSelector: '#cover-lookup-modal',
      modalSubtitleSelector: '#cover-lookup-modal-subtitle',
      manualUrlInputSelector: '#cover-lookup-pasted-urls',
      manualExtractButtonSelector: '[data-add-cover-lookup-remote="1"]',
      initialGalleryLoadingSelector,
      async waitForPageCondition(predicate, options, selectors) {
        assert.equal(options.timeout, 30000);
        observed.push(predicate(selectors));
        loadingSection = 'resolving';
        observed.push(predicate(selectors));
        loadingSection = '';
        observed.push(predicate(selectors));
        loadingSection = 'pasted';
        observed.push(predicate(selectors));
      },
    });

    await actions.waitForModalResultsReady();
  } finally {
    globalThis.document = originalDocument;
    globalThis.HTMLElement = originalHTMLElement;
    globalThis.HTMLTextAreaElement = originalHTMLTextAreaElement;
    globalThis.HTMLButtonElement = originalHTMLButtonElement;
  }

  assert.deepEqual(observed, [false, false, true, true]);
});

test('utility loop summaries read the group header instead of a saved-loop title', () => {
  const loops = read('tests/e2e/actions/utilityLoopsActions.js');
  const loopEntryCard = read('tests/e2e/poms/utilityLoopEntryCard.js');

  assert.match(loops, /entryCard\.detailTitle\.textContent\(\)/);
  assert.match(loopEntryCard, /this\.detailTitle\s*=\s*this\.detailHeader\.locator\('\.utility-detail-title'\)/);
  assert.doesNotMatch(loops, /\.locator\s*\(/);
});

test('loop playback clicks once before waiting for preload-none media readiness', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/utilityLoopsActions.js')).href;
  const { UtilityLoopsActions } = await import(moduleUrl);
  const events = [];
  const entry = {
    async count() { return 1; },
    async getAttribute(name) {
      assert.equal(name, 'data-utility-loop-entry');
      return 'loop-1';
    },
  };
  const actions = new UtilityLoopsActions({
    loopEntryCard: {
      entryByName(name) {
        assert.equal(name, 'Exact Loop');
        return entry;
      },
      playButtonForEntry(receivedEntry) {
        assert.equal(receivedEntry, entry);
        return { async click() { events.push('click'); } };
      },
    },
  });
  actions.waitForLoopMediaReady = async () => events.push('media-ready');
  actions.waitForLoopPlayback = async () => events.push('playing');
  actions.readLoopPlaybackSnapshot = async () => ({ currentTime: 0 });
  actions.waitForLoopProgress = async () => events.push('progress');

  const loopId = await actions.playLoopByName('Exact Loop');

  assert.equal(loopId, 'loop-1');
  assert.deepEqual(events, ['click', 'media-ready', 'playing', 'progress']);
});

test('loop playback fails loudly when an exact name identifies duplicate entries', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/utilityLoopsActions.js')).href;
  const { UtilityLoopsActions } = await import(moduleUrl);
  let clicked = false;
  const actions = new UtilityLoopsActions({
    loopEntryCard: {
      entryByName() {
        return { async count() { return 2; } };
      },
      playButtonForEntry() {
        return { async click() { clicked = true; } };
      },
    },
  });

  await assert.rejects(
    actions.playLoopByName('Duplicate Loop'),
    /exactly one saved loop entry named "Duplicate Loop", found 2/,
  );
  assert.equal(clicked, false);
});

test('loop functional coverage proves progress, repeat, and both live control orders', () => {
  const spec = read('tests/e2e/specs/loops.functional.spec.js');
  const actions = read('tests/e2e/actions/utilityLoopsActions.js');
  const pom = read('tests/e2e/poms/utilityLoopEntryCard.js');

  assert.match(spec, /FTC-UTIL-LOOPS-021 \/ FTC-UTIL-LOOPS-023 \/ FTC-UTIL-LOOPS-024/);
  assert.match(
    spec,
    /openTab\('appearance'\)[\s\S]*utilityAppearanceActions\.waitForReady\(\)[\s\S]*utilityAppearanceActions\.saveSeekbarMode\('waveform'\)[\s\S]*settingsModalAppBarActions\.closeSettings\(\)[\s\S]*waitForRenderedWaveform/,
  );
  assert.match(
    spec,
    /waitForRepeatCycle\(loopId\)[\s\S]*setSpeedByName\('Warmup Loop', 0\.75\)[\s\S]*stepPitchByName\([\s\S]*'Warmup Loop'/,
  );
  assert.match(
    spec,
    /stepPitchByName\([\s\S]*'Transition Loop'[\s\S]*setSpeedByName\('Transition Loop', 1\.25\)/,
  );
  assert.match(spec, /pitched\.restored\.currentTime\)[\s\S]*toBeLessThanOrEqual\(pitched\.restored\.duration\)/);
  assert.match(spec, /pitched\.restored\.currentTime\)[\s\S]*toBeGreaterThanOrEqual\([\s\S]*pitched\.requested\.currentTime/);
  assert.match(spec, /pitched\.requested\.duration - nestedLoopDurationSeconds/);
  assert.match(spec, /pitched\.restored\.duration - pitched\.requested\.duration/);
  assert.match(spec, /pitched\.progressed\.duration - pitched\.requested\.duration/);
  assert.match(spec, /readRepeatPressedByName\('Warmup Loop'\)[\s\S]*waitForRepeatCycle\(loopId\)/);
  assert.match(
    spec,
    /pressSpaceBeforeLoopOwnership\(LOOP_TRACK_TITLE[\s\S]*pressSpaceForOwnedLoopByName\([\s\S]*'Warmup Loop'[\s\S]*pressNeutralSpaceForOwnedLoop\([\s\S]*clickOwnershipSurface\(\)[\s\S]*pressNeutralSpaceAfterGlobalReclaim\([\s\S]*pressSpaceForOwnedLoopByName\([\s\S]*openTab\('rules'\)[\s\S]*openTab\('loops'\)[\s\S]*pressSpaceAfterLoopOwnershipReset/,
  );
  assert.doesNotMatch(spec, /\.locator\s*\(|\.evaluate\s*\(|page\.route\s*\(|\.press\(['"]Space['"]\)|page\.keyboard/);
  assert.match(actions, /currentTime >= expected\.afterCurrentTime \+ expected\.minimumDelta/);
  assert.match(actions, /waitForRepeatCycle\(loopId/);
  assert.match(actions, /waitForResponse\([\s\S]*\/loops\/pitch-preview/);
  assert.match(actions, /if \(!mediaUrl\)[\s\S]*pitch preview response omitted media_url/);
  assert.match(actions, /return \{ requested, restored, progressed \}/);
  assert.match(actions, /readRepeatPressedByName\(name\)/);
  assert.match(actions, /readLoopContinuity\(previousHandle, loopId\)/);
  const loopsTab = read('tests/e2e/poms/utilityLoopsTab.js');
  // The window's own part: with a window open the focus is never left on the page behind it.
  assert.match(loopsTab, /this\.neutralKeyboardTarget = page\.locator\('#utility-modal \[data-window-focus\]'\)/);
  assert.match(actions, /detailTitle\.click\(\)[\s\S]*neutralControl = this\.utilityLoopsTab\.neutralKeyboardTarget/);
  assert.match(actions, /pressSpaceBeforeLoopOwnership\(groupTitle[\s\S]*neutralControl\.focus\(\)[\s\S]*neutralControl\.press\('Space'\)/);
  assert.match(actions, /pressSpaceForOwnedLoopByName\(name, expected[\s\S]*playButton\.focus\(\)[\s\S]*playButton\.press\('Space'\)[\s\S]*waitForLoopPlaybackState/);
  assert.match(actions, /pressNeutralSpaceForOwnedLoop\(groupTitle, loopId, expected[\s\S]*neutralControl\.press\('Space'\)[\s\S]*waitForLoopPlaybackState/);
  assert.match(actions, /pressNeutralSpaceAfterGlobalReclaim\(groupTitle, loopId, expectedLoop[\s\S]*neutralControl\.press\('Space'\)[\s\S]*afterSpace[\s\S]*waitForLoopPlaybackState/);
  assert.match(actions, /pressSpaceAfterLoopOwnershipReset\(groupTitle[\s\S]*neutralControl\.press\('Space'\)[\s\S]*afterSpace/);
  assert.doesNotMatch(actions, /\.locator\s*\(/);
  const player = read('tests/e2e/actions/globalPlayerActions.js');
  const playerPom = read('tests/e2e/poms/globalPlayer.js');
  assert.match(playerPom, /this\.ownershipSurface\s*=\s*this\.title/);
  assert.match(player, /clickOwnershipSurface\(\)[\s\S]*ownershipSurface\.click\(\)[\s\S]*expect\(after\)\.toEqual\(before\)/);
  assert.doesNotMatch(player, /\.locator\s*\(/);
  assert.match(pom, /audioByLoopId\(loopId\)/);
  assert.match(pom, /speedOptionForEntry\(entry, speed\)/);
  assert.match(pom, /pitchStepButtonForEntry\(entry, step\)/);
  assert.match(pom, /repeatPressedForEntry\(entry\)/);
});

test('main loop playhead waiter synchronizes a bounded baseline and accepts legal wrap', () => {
  const source = read('tests/e2e/actions/globalPlayerActions.js');
  const spec = read('tests/e2e/specs/loops.functional.spec.js');
  const helperStart = source.indexOf('async waitForMainLoopPlayheadAdvance(');
  const helperEnd = source.indexOf('\n  async setLoopRange(', helperStart);
  assert.ok(helperStart >= 0 && helperEnd > helperStart, 'Expected the main-loop playhead helper.');
  const helper = source.slice(helperStart, helperEnd);

  assert.match(
    helper,
    /readLoopEditorSnapshot\(\)/,
    'the waiter must read the active loop bounds before choosing a baseline',
  );
  assert.match(helper, /startSeconds/);
  assert.match(helper, /endSeconds/);
  assert.ok(
    (helper.match(/waitForPageCondition\s*\(/g) || []).length >= 2,
    'the waiter must first synchronize inside the loop, then observe movement from that baseline',
  );
  assert.match(
    helper,
    /(currentValue|timelineValue|value)\s*>=\s*expected\.(?:startSeconds|loopStart)[^}]*\1\s*<=\s*expected\.(?:endSeconds|loopEnd)/s,
    'the synchronization phase must reject a stale baseline outside the active loop bounds',
  );
  assert.match(
    helper,
    /(?:baseline|synchronized)[^;=]*=\s*await\s+(?:this\.)?(?:readMainLoopVisualState|globalPlayer\.readMainLoopVisualSnapshot)\(\)/,
    'the forward-movement baseline must be captured after loop-bound synchronization',
  );
  assert.match(
    helper,
    /\|\|[^}]*(?:wrapped|wrap|startSeconds|loopStart)[^}]*(?:baseline|afterValue)/s,
    'the movement predicate must accept a legal end-to-start loop wrap',
  );
  assert.match(
    helper,
    /(?:endSeconds|loopEnd)[^;\n]*-[^;\n]*(?:baseline|afterValue)[^;\n]*\+[^;\n]*(?:currentValue|timelineValue|value)[^;\n]*-[^;\n]*(?:startSeconds|loopStart)/,
    'wrapped progress must be measured as circular forward delta across the loop boundary',
  );
  assert.doesNotMatch(
    helper,
    /Number\(timeline\.value\s*\|\|\s*0\)\s*>=\s*expected\.afterValue\s*\+\s*expected\.minimumDelta/,
    'a single monotonic comparison against the stale pre-range value can never observe wrap',
  );
  assert.match(helper, /timeout:\s*options\.timeout\s*\|\|\s*60000/);
  assert.doesNotMatch(helper, /retry|waitForTimeout/);
  assert.doesNotMatch(
    spec,
    /waitForMainLoopPlayheadAdvance\([^)]*\)[^;]{0,240}\.timeline\.value\)\s*\.toBeGreaterThan\(/s,
    'the scenario must trust the wrap-aware helper rather than reimpose a final monotonic assertion',
  );
});

test('loop hover evidence moves the real mouse to target geometry without locator scrolling', () => {
  const actions = read('tests/e2e/actions/globalPlayerActions.js');
  const savedActions = read('tests/e2e/actions/utilityLoopsActions.js');
  const helperStart = actions.indexOf('async hoverLoopAction(');
  const helperEnd = actions.indexOf('\n  async moveAwayFromLoopAction(', helperStart);
  assert.ok(helperStart >= 0 && helperEnd > helperStart, 'Expected the loop hover action helper.');
  const helper = actions.slice(helperStart, helperEnd);

  assert.match(helper, /const bounds = await locator\.boundingBox\(\)/);
  assert.match(helper, /if \(!bounds\)[\s\S]*throw new Error/);
  assert.match(
    helper,
    /page\.mouse\.move\(\s*bounds\.x \+ \(bounds\.width \/ 2\),\s*bounds\.y \+ \(bounds\.height \/ 2\),?\s*\)/,
    'hover state must come from the actual pointer at the rendered target center',
  );
  assert.doesNotMatch(
    helper,
    /locator\.hover\s*\(|\.hover\s*\(/,
    'locator.hover may scroll an overflowing active pod and corrupt the tightly clipped evidence',
  );

  const savedHelperStart = savedActions.indexOf('async hoverLoopActionByName(');
  const savedHelperEnd = savedActions.indexOf('\n  async moveAwayFromLoopActionByName(', savedHelperStart);
  assert.ok(savedHelperStart >= 0 && savedHelperEnd > savedHelperStart, 'Expected the saved-loop hover action helper.');
  const savedHelper = savedActions.slice(savedHelperStart, savedHelperEnd);
  assert.match(savedHelper, /page\.mouse\.move\(/);
  assert.match(savedHelper, /controlStyleForEntry\(entry\)\.getAttribute\('data-loop-control-style'\)/);
  assert.match(savedHelper, /getAttribute\('data-loop-action-state'\) === 'editing'/);
  assert.match(
    savedHelper,
    /toHaveAttribute\('data-loop-action-engaged', 'true'\)[\s\S]*expectedWidth = style === 'companion' \? \(editing \? 88 : 58\) : \(editing \? 65 : 34\)[\s\S]*readLoopPodWidth\(entry\)[\s\S]*toBeLessThanOrEqual\(1 \/ \(64 \* 0\.8\)\)[\s\S]*readLoopActionVisualSnapshot/,
    'saved-loop hover must settle the approved style and edit-state pod width before measuring geometry',
  );
  assert.doesNotMatch(savedHelper, /waitForTimeout|timeout\s*:/);
});

test('main loop range actions use the editor frozen duration exposed by the production handles', () => {
  const pom = read('tests/e2e/poms/globalPlayer.js');
  const actions = read('tests/e2e/actions/globalPlayerActions.js');
  const snapshotStart = pom.indexOf('async readLoopEditorSnapshot(');
  const snapshotEnd = pom.indexOf('\n  async readLoopActionVisualSnapshot(', snapshotStart);
  const rangeStart = actions.indexOf('async setLoopRange(');
  const rangeEnd = actions.indexOf('\n  async clickLoopRangeAt(', rangeStart);
  assert.ok(snapshotStart >= 0 && snapshotEnd > snapshotStart, 'Expected the loop editor snapshot helper.');
  assert.ok(rangeStart >= 0 && rangeEnd > rangeStart, 'Expected the loop range action helper.');
  const snapshot = pom.slice(snapshotStart, snapshotEnd);
  const range = actions.slice(rangeStart, rangeEnd);

  assert.match(
    snapshot,
    /loopStartHandle\.getAttribute\(['"]aria-valuemax['"]\)/,
    'the POM must read the duration rendered by the production range controller',
  );
  assert.match(snapshot, /duration\s*:\s*Number\(/);
  assert.match(range, /readLoopEditorSnapshot\(\)/);
  assert.match(range, /startSeconds\)\s*\/\s*(?:snapshot|editor|loop)\.duration/);
  assert.match(range, /endSeconds\)\s*\/\s*(?:snapshot|editor|loop)\.duration/);
  assert.doesNotMatch(
    range,
    /readPlaybackTiming\(\)/,
    'transport timing may advance to a continuity role after the loop editor freezes its duration',
  );
});

test('loop creation coverage uses the shared app dialog and POM-owned inline range surfaces', () => {
  const playerPom = read('tests/e2e/poms/globalPlayer.js');
  const playerActions = read('tests/e2e/actions/globalPlayerActions.js');
  const loopPom = read('tests/e2e/poms/utilityLoopEntryCard.js');
  const loopActions = read('tests/e2e/actions/utilityLoopsActions.js');
  const spec = read('tests/e2e/specs/loops.functional.spec.js');
  const expirySpec = read('tests/e2e/specs/loop-edit-expiry.functional.spec.js');

  for (const selector of [
    '#loop-name-modal',
    '#loop-name-form',
    '#loop-name-input',
    '#loop-name-error',
    '#loop-name-cancel',
    '#loop-name-submit',
  ]) {
    assert.match(playerPom, new RegExp(selector.replace('#', '\\#')));
  }
  assert.doesNotMatch(playerActions, /\.once\(['"]dialog['"]|showBrowserPrompt|dialog\.accept/);
  assert.match(playerActions, /submitBlankLoopName\(options/);
  assert.match(playerActions, /loopNameInput\.press\('Enter'\)/);
  assert.match(playerActions, /cancelLoopNameDialog\(options/);

  assert.match(loopPom, /\[data-saved-loop-main-surface\]/);
  assert.match(loopPom, /data-loop-range-owner="saved-loop-/);
  assert.match(loopPom, /canvas\[data-loop-range-waveform\]/);
  assert.match(loopPom, /getByRole\('slider', \{/);
  assert.match(loopPom, /name: boundary === 'start' \? 'Loop start' : 'Loop end'/);
  assert.match(loopPom, /\[data-loop-time\]/);
  assert.doesNotMatch(loopPom, /\[data-loop-range-time="(?:start|end)"\]/);
  assert.doesNotMatch(loopPom, /data-saved-loop-editor|data-saved-loop-waveform|data-saved-loop-handle/);
  assert.match(loopActions, /revealCreateAnotherLoopEditorByName\(name/);
  assert.match(loopActions, /waitForAutomaticLoopEditorExpiryByName\(name/);
  assert.match(loopActions, /dragLoopBoundaryByName\(name, boundary, targetFraction\)/);
  assert.match(loopActions, /page\.mouse\.down\(\)[\s\S]*page\.mouse\.move\([\s\S]*page\.mouse\.up\(\)/);
  assert.doesNotMatch(loopActions, /\.locator\s*\(/);

  assert.match(spec, /submitBlankLoopName\(\)[\s\S]*cancelLoopNameDialog\(\)/);
  assert.match(spec, /saveLoopWithName\('Warmup Loop', \{ submitWithEnter: true \}\)/);
  assert.match(spec, /readLoopEditorStateByName\('Warmup Loop'\)[\s\S]*editor: false/);
  assert.match(spec, /revealCreateAnotherLoopEditorByName\('Warmup Loop'\)/);
  assert.match(expirySpec, /installLoopEditExpiryClock\(\)/);
  assert.match(expirySpec, /pauseLoopEditExpiryClockBeforeRenewal\(\)\)\.paused\)\.toBe\(false\);\s*await globalPlayerActions\.dragLoopBoundary\('end', 0\.8\)/);
  assert.match(expirySpec, /dragLoopBoundary\('end', 0\.8\)[\s\S]*pauseToReleasePlaybackClaim\(\)[\s\S]*advanceLoopEditExpiryClock\(299000\)[\s\S]*expectLoopEditorActive\(\)[\s\S]*advanceLoopEditExpiryClock\(1000\)[\s\S]*waitForAutomaticLoopEditorExpiry\(\)/);
  assert.match(expirySpec, /waitForRepeatCycle\(untouchedEditor\.loopId\)[\s\S]*advanceLoopEditExpiryClock\(13000\)[\s\S]*expectCreateAnotherLoopEditorActiveByName\(SAVED_LOOP_NAME\)[\s\S]*advanceLoopEditExpiryClock\(2000\)[\s\S]*waitForAutomaticLoopEditorExpiryByName\(SAVED_LOOP_NAME\)/);
  assert.match(spec, /dragLoopBoundaryByName\('Warmup Loop', 'start', 0\.25\)/);
  assert.match(spec, /dragLoopBoundaryByName\('Warmup Loop', 'end', 0\.75\)/);
  assert.match(spec, /activateCreateAnotherLoopByName\('Warmup Loop'\)[\s\S]*cancelLoopNameDialog\(\)[\s\S]*activateCreateAnotherLoopByName\('Warmup Loop'\)[\s\S]*submitLoopName\('Transition Loop'\)/);
  assert.doesNotMatch(spec, /\.locator\s*\(|\.evaluate\s*\(|waitForTimeout\s*\(|page\.once\(['"]dialog['"]|page\.route\s*\(/);
  assert.doesNotMatch(expirySpec, /\.locator\s*\(|\.evaluate\s*\(|waitForTimeout\s*\(|page\.once\(['"]dialog['"]|page\.route\s*\(/);
});

test('loop expiry clock freezes only before the renewing drag and resumes after measurement', async () => {
  const { GlobalPlayerActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/globalPlayerActions.js')).href);
  const calls = [];
  const actions = new GlobalPlayerActions({
    readWallClockTimeMs: async () => 10000,
    page: { clock: {
      pauseAt: async time => calls.push(['pauseAt', time]),
      fastForward: async duration => calls.push(['fastForward', duration]),
      resume: async () => calls.push(['resume']),
    } },
  });
  actions.expectLoopEditorActive = async () => { calls.push(['verifyActive']); return { paused: false }; };
  assert.deepEqual(await actions.pauseLoopEditExpiryClockBeforeRenewal(), { paused: false });
  await actions.advanceLoopEditExpiryClock(299000);
  await actions.advanceLoopEditExpiryClock(299000);
  await actions.advanceLoopEditExpiryClock(1000);
  await actions.resumeLoopEditExpiryClock();
  assert.deepEqual(calls, [
    ['pauseAt', 11000], ['verifyActive'],
    ['fastForward', 299000], ['fastForward', 299000], ['fastForward', 1000], ['resume'],
  ]);
});

test('loop entry names use exact escaped matching rather than substring matching', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/utilityLoopEntryCard.js')).href;
  const { UtilityLoopEntryCard } = await import(moduleUrl);
  let capturedTitlePattern = null;
  const locator = {
    locator() { return locator; },
    getByRole() { return locator; },
    filter(options) {
      if (options.hasText) capturedTitlePattern = options.hasText;
      return locator;
    },
    first() { return locator; },
  };
  const entryCard = new UtilityLoopEntryCard({ locator: () => locator });

  entryCard.entryByName('Cover (Live)');

  assert.ok(capturedTitlePattern instanceof RegExp);
  assert.equal(capturedTitlePattern.test('Cover (Live)'), true);
  assert.equal(capturedTitlePattern.test('  Cover (Live)  '), true);
  assert.equal(capturedTitlePattern.test('Cover (Live) Extended'), false);
  assert.equal(capturedTitlePattern.test('My Cover (Live)'), false);
});

test('Problematic Files reads visible rows in one POM-owned browser snapshot', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/utilityProblematicFilesActions.js')).href;
  const { UtilityProblematicFilesActions } = await import(moduleUrl);
  let evaluateAllCalls = 0;
  const row = {
    getAttribute(name) {
      assert.equal(name, 'data-problematic-album-key');
      return 'neal morse::?';
    },
    querySelector(selector) {
      return {
        '.utility-list-item-title': { textContent: '?' },
        '.utility-list-item-subtitle': { textContent: 'Neal Morse' },
        '.utility-list-item-year': { textContent: '2023' },
        '.utility-list-item-issues': { textContent: '2 issues' },
      }[selector] || null;
    },
  };
  const actions = new UtilityProblematicFilesActions({
    listItems: {
      async evaluateAll(callback, selectors) {
        evaluateAllCalls += 1;
        return callback([row], selectors);
      },
    },
    listItemTitleSelector: '.utility-list-item-title',
    listItemSubtitleSelector: '.utility-list-item-subtitle',
    listItemYearSelector: '.utility-list-item-year',
    listItemIssuesSelector: '.utility-list-item-issues',
  });

  assert.deepEqual(await actions.readVisibleListItems(), [{
    key: 'neal morse::?',
    title: '?',
    meta: 'Neal Morse \u00b7 2023',
    issues: '2 issues',
  }]);
  assert.equal(evaluateAllCalls, 1);
});

test('Problematic Files readiness uses one POM-owned condition over the real rendered surface', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/utilityProblematicFilesActions.js')).href;
  const { UtilityProblematicFilesActions } = await import(moduleUrl);
  const originalDocument = global.document;
  try {
    const visibleElement = (textContent = '') => ({
      offsetWidth: 1,
      offsetHeight: 0,
      getClientRects: () => [],
      textContent,
    });
    global.document = {
      querySelector(selector) {
        return {
          '[data-problematic-album-key]': visibleElement(),
          '[data-problematic-album-key].is-active': visibleElement(),
          '#utility-problematic-detail .utility-detail-title': visibleElement('Cover to Cover'),
        }[selector] || null;
      },
    };
    let waitCalls = 0;
    const actions = new UtilityProblematicFilesActions({
      listItemSelector: '[data-problematic-album-key]',
      activeListItemSelector: '[data-problematic-album-key].is-active',
      detailTitleSelector: '#utility-problematic-detail .utility-detail-title',
      listEmptyStateSelector: '#utility-problematic-list .utility-empty-state',
      async waitForPageCondition(callback, options, argument) {
        waitCalls += 1;
        assert.equal(options.timeout, 4321);
        assert.equal(argument.requirePopulated, true);
        assert.equal(callback(argument), true);
      },
    });

    await actions.waitForReady({ timeout: 4321, requirePopulated: true });
    assert.equal(waitCalls, 1);
  } finally {
    global.document = originalDocument;
  }
});

test('Problematic Files mutation completion ignores matching identities outside its sidebar list', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/utilityProblematicFilesActions.js')).href;
  const { UtilityProblematicFilesActions } = await import(moduleUrl);
    let disposed = false;
    let stopped = false;
    let delegated = null;
    const actions = new UtilityProblematicFilesActions({
      activeListItem: { async count() { return 0; } },
      detailEmptyState: { async textContent() { return ' Select an entry from the list to see the details. '; } },
      async waitForMutationRemovalWithoutSelection(expected, options) {
        delegated = { expected, options };
      },
    });
    actions.mutationObservation = {
      async evaluate(stop) { stop({ stop() { stopped = true; } }); },
      async dispose() { disposed = true; },
    };

    const expected = { removedKey: 'album-removed', previousKey: 'album-previous', previousTop: 136, scrollTop: 237 };
    assert.deepEqual(await actions.waitForMutationRemovalWithoutSelection(expected, { timeout: 4321 }), {
      activeCount: 0,
      detailText: 'Select an entry from the list to see the details.',
    });
    assert.deepEqual(delegated, { expected, options: { timeout: 4321 } });
    assert.equal(stopped, true, 'the observers are disconnected, not only released');
    assert.equal(disposed, true);

  const pom = read('tests/e2e/poms/utilityProblematicFilesTab.js');
  const helper = pom
    .split('async waitForMutationRemovalWithoutSelection', 2)[1]
    .split('\n  get ', 1)[0];
  assert.match(helper, /const list = document\.querySelector\(value\.listSelector\)/);
  assert.match(helper, /list\.querySelectorAll\(value\.itemSelector\)/);
  assert.match(helper, /!list\.querySelector\(value\.activeSelector\)/);
});

test('Settings measurement prepares the real button action and observes the modal in one POM condition', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/settingsModalAppBarActions.js')).href;
  const { SettingsModalAppBarActions } = await import(moduleUrl);
  const originalDocument = global.document;
  try {
    let tabPending = true;
    const visibleElement = { offsetWidth: 1, offsetHeight: 0, getClientRects: () => [], hasAttribute: name => tabPending && name === 'data-utility-tab-pending' };
    global.document = {
      querySelector(selector) {
        return ['#utility-modal', '#utility-modal [role="dialog"][aria-label="Settings"]', '#utility-modal [role="tablist"][aria-label="Settings sections"]', '.utility-modal-body'].includes(selector)
          ? visibleElement
          : null;
      },
    };
    const clickOptions = [];
    let conditionCalls = 0;
    const actions = new SettingsModalAppBarActions({
      settingsButton: {
        async click(options) { clickOptions.push(options); },
      },
      modalSelector: '#utility-modal',
      titleSelector: '#utility-modal-title',
      modalBodySelector: '.utility-modal-body',
      async waitForPageCondition(callback, options, argument) {
        conditionCalls += 1;
        assert.equal(options.timeout, 4321);
        assert.equal(callback(argument), false, 'a visible body still hidden for its tab render is not open');
        tabPending = false;
        assert.equal(callback(argument), true);
      },
    });

    await actions.prepareToOpenSettings();
    await actions.waitForOpen({ timeout: 4321 });
    assert.deepEqual(clickOptions, [{ trial: true }]);
    assert.equal(conditionCalls, 1);
  } finally {
    global.document = originalDocument;
  }
});

test('Problematic Files selection polling preserves POM selectors in the serialized argument', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/utilityProblematicFilesActions.js')).href;
  const { UtilityProblematicFilesActions } = await import(moduleUrl);
  const originalState = global.state;
  const originalDocument = global.document;
  const originalGetSelected = global.getSelectedProblematicAlbum;
  try {
    let artistDetailVisible = false;
    global.state = { utility: { selectedProblematicKey: 'neal morse::?' } };
    global.document = {
      querySelector(selector) {
        if (selector === '[data-problematic-album-key].is-active') {
          return { getAttribute: () => 'neal morse::?' };
        }
        if (selector === '#utility-problematic-detail .utility-detail-title') {
          return { textContent: '?' };
        }
        if (selector === '#utility-problematic-detail [data-musicbrainz-artist-problem]') {
          return artistDetailVisible
            ? { getAttribute: () => '7' }
            : null;
        }
        return null;
      },
    };
    global.getSelectedProblematicAlbum = () => ({ key: 'neal morse::?', detail_loaded: true });
    const actions = new UtilityProblematicFilesActions({
      activeListItemSelector: '[data-problematic-album-key].is-active',
      artistDetailSelector: '#utility-problematic-detail [data-musicbrainz-artist-problem]',
      detailTitleSelector: '#utility-problematic-detail .utility-detail-title',
      async waitForPageCondition(callback, options, argument) {
        assert.equal(options.timeout, 4321);
        assert.deepEqual(argument, {
          key: 'neal morse::?',
          title: '?',
          activeListItemSelector: '[data-problematic-album-key].is-active',
          artistDetailSelector: '#utility-problematic-detail [data-musicbrainz-artist-problem]',
          detailTitleSelector: '#utility-problematic-detail .utility-detail-title',
        });
        assert.equal(callback(argument), true);
        global.getSelectedProblematicAlbum = () => ({
          key: 'neal morse::?',
          entity_kind: 'artist',
          local_artist_id: 7,
          detail_loaded: false,
        });
        assert.equal(callback(argument), false, 'stale detail cannot satisfy artist selection');
        artistDetailVisible = true;
        assert.equal(
          callback(argument),
          true,
          'matching visible artist detail is authoritative even though its summary row remains unloaded',
        );
      },
    });

    await actions.waitForSelectedDetailSelection(
      { expectedKey: 'neal morse::?', expectedTitle: '?' },
      { timeout: 4321 },
    );
  } finally {
    global.state = originalState;
    global.document = originalDocument;
    global.getSelectedProblematicAlbum = originalGetSelected;
  }
});

test('loop E2E helpers use the shared accessible scissors and range production surfaces', () => {
  const globalPlayer = read('tests/e2e/poms/globalPlayer.js');
  const savedLoop = read('tests/e2e/poms/utilityLoopEntryCard.js');
  const globalActions = read('tests/e2e/actions/globalPlayerActions.js');
  const savedActions = read('tests/e2e/actions/utilityLoopsActions.js');

  assert.match(globalPlayer, /data-loop-action-owner="global-player"/);
  assert.match(globalPlayer, /getByRole\('button', \{ name: 'Create a loop', exact: true \}\)/);
  assert.match(globalPlayer, /getByRole\('slider', \{ name: 'Loop start', exact: true \}\)/);
  assert.match(globalPlayer, /legacyLoopButton/);
  assert.match(globalPlayer, /legacyLoopPopup/);
  assert.match(savedLoop, /data-loop-action-owner/);
  assert.match(savedLoop, /name: 'Create another loop', exact: true/);
  assert.match(savedLoop, /data-loop-range-owner="saved-loop-/);
  assert.match(globalActions, /(?:enter|open)Loop(?:Edit|Creation)/i);
  assert.match(globalActions, /(?:drag|move)Loop(?:Start|End|Boundary|Handle)/i);
  assert.match(savedActions, /(?:enter|open)SavedLoop(?:Edit|Creation)|createAnotherLoop/i);
  assert.match(savedActions, /(?:cancel|escape)[^\n]*Loop/i);

  const compactLayoutStart = savedLoop.indexOf('async readCompactLayoutSnapshot(');
  const compactLayoutEnd = savedLoop.indexOf('\n  async readLoopActionVisualSnapshot(', compactLayoutStart);
  const compactLayoutHelper = savedLoop.slice(compactLayoutStart, compactLayoutEnd);
  assert.match(
    compactLayoutHelper,
    /this\.loopActionForEntry\(entry\)\.boundingBox\(\)/,
    'compact layout must measure the persistent action root in idle and active states',
  );
  assert.doesNotMatch(
    compactLayoutHelper,
    /this\.loopScissorsButtonForEntry\(entry\)\.boundingBox\(\)/,
    'compact layout must not wait for the hidden idle Enter button while editing',
  );
  assert.match(
    compactLayoutHelper,
    /scissorsBounds\s*:\s*(?:action|loopAction|actionRoot)Bounds/,
    'the stable root bounds must preserve the existing scissorsBounds result contract',
  );
  assert.doesNotMatch(
    compactLayoutHelper,
    /if \([^)]*!pitchBounds/,
    'compact layout measurement must remain usable while edit mode intentionally hides pitch',
  );
  assert.match(
    compactLayoutHelper,
    /pitchBounds,/,
    'idle-mode callers must still receive pitch geometry and enforce its visible placement',
  );
});

test('loop range E2E coverage measures rendered geometry and preserves in-drag synchronization evidence', () => {
  const spec = read('tests/e2e/specs/loops.functional.spec.js');
  const globalPom = read('tests/e2e/poms/globalPlayer.js');
  const globalActions = read('tests/e2e/actions/globalPlayerActions.js');
  const savedPom = read('tests/e2e/poms/utilityLoopEntryCard.js');
  const savedActions = read('tests/e2e/actions/utilityLoopsActions.js');

  for (const source of [globalPom, savedPom]) {
    assert.match(source, /selectionLeftFraction/);
    assert.match(source, /selectionRightFraction/);
    assert.match(source, /selectionStartErrorPixels/);
    assert.match(source, /selectionEndErrorPixels/);
    assert.match(source, /getComputedStyle\([^)]*\)\.cursor/);
    assert.match(source, /timeWaveformOverlap/);
    assert.match(source, /playerHeight/);
    assert.match(source, /waveformHeight/);
  }
  assert.match(globalPom, /metadataWaveformGap/);
  assert.match(globalPom, /coverCenterY/);
  assert.match(globalPom, /playCenterY/);
  assert.match(globalPom, /timelineCenterY/);
  assert.match(globalPom, /mainLeftGapFromPlay/);
  const actionVisualStart = globalPom.indexOf('async readLoopActionVisualSnapshot(');
  const actionVisualEnd = globalPom.indexOf('\n  async readMainLoopVisualSnapshot(', actionVisualStart);
  assert.ok(actionVisualStart >= 0 && actionVisualEnd > actionVisualStart, 'Expected the main-player visual snapshot helper.');
  const actionVisualHelper = globalPom.slice(actionVisualStart, actionVisualEnd);
  assert.match(
    actionVisualHelper,
    /this\.timeline\.boundingBox\(\)/,
    'centerline evidence must measure the exact native 36px idle/playing timeline surface',
  );
  assert.doesNotMatch(actionVisualHelper, /this\.loopRangeOwner\.boundingBox\(\)/);
  assert.match(savedPom, /pitchVisible:\s*Boolean\(pitchBox\)/);
  assert.match(savedPom, /timestampVisible:\s*visibility\.timeSlot/);

  for (const source of [globalActions, savedActions]) {
    assert.match(
      source,
      /mouse\.down\(\)[\s\S]*mouse\.move\([\s\S]*const dragSnapshot = await[\s\S]*mouse\.up\(\)[\s\S]*dragSnapshot/,
      'drag actions must retain rendered evidence before pointer-up',
    );
  }

  assert.match(spec, /cursors\.surface\)\.toBe\('default'\)/);
  assert.match(
    spec,
    /Math\.abs\(opened\.playerHeight - 100\)\)\.toBeLessThanOrEqual\(1\)/,
  );
  assert.match(spec, /opened\.waveformHeight\)\.toBe\(56\)/);
  assert.doesNotMatch(spec, /opened\.playerHeight\)\.toBe\(78\)/);
  assert.match(spec, /opened\.metadataWaveformGap\)\.toBeGreaterThanOrEqual\(3\)/);
  assert.doesNotMatch(spec, /opened\.waveformHeight\)\.toBe\(36\)/);
  assert.match(
    spec,
    /playingPlayerLayout\.coverCenterY - playingPlayerLayout\.playCenterY[\s\S]*toBeLessThanOrEqual\(1\)/,
  );
  assert.match(
    spec,
    /unavailable\.visual\.coverCenterY\)\.not\.toBeNull\(\)[\s\S]*unavailable\.visual\.coverCenterY - unavailable\.visual\.playCenterY[\s\S]*toBeLessThanOrEqual\(1\)[\s\S]*unavailable\.visual\.timelineCenterY - unavailable\.visual\.playCenterY\)[\s\S]*toBeLessThanOrEqual\(1\)[\s\S]*expectApprovedCapsuleSpacing\(unavailable\.visual\)/,
    'the no-track placeholder keeps controls and timeline on their shared centerline',
  );
  assert.match(
    spec,
    /playingPlayerLayout\.timelineCenterY - playingPlayerLayout\.playCenterY[\s\S]*toBeLessThanOrEqual\(1\)/,
  );
  assert.match(
    spec,
    /idle\.timelineCenterY - playingPlayerLayout\.timelineCenterY[\s\S]*toBeLessThanOrEqual\(1\)/,
  );
  assert.match(
    spec,
    /idle\.mainAreaBounds\.x - playingPlayerLayout\.mainAreaBounds\.x[\s\S]*toBeLessThanOrEqual\(1\)/,
  );
  assert.match(spec, /approvedCapsulePlayGap = 8 \+ \(\(56 - 48\) \/ 2\)/);
  assert.match(spec, /visual\.playBounds\.width - 48\)\)\.toBeLessThanOrEqual\(1\)/);
  assert.match(spec, /visual\.clusterBounds\.width - 56\)\)\.toBeLessThanOrEqual\(1\)/);
  assert.match(spec, /timelineLeftGapFromPlay - approvedCapsulePlayGap\)\)\.toBeLessThanOrEqual\(1\)/);
  assert.match(spec, /expectApprovedCapsuleSpacing\(playingPlayerLayout\)/);
  assert.match(spec, /expectApprovedCapsuleSpacing\(idle\)/);
  assert.match(actionVisualHelper, /this\.expandedPlaybackControls\.root\.boundingBox\(\)/);
  assert.match(spec, /cursors\.startHandle\)\.toBe\('grab'\)/);
  assert.match(spec, /dragSnapshot\.cursors\.startHandle\)\.toBe\('grabbing'\)/);
  assert.match(spec, /pitchVisible\)\.toBe\(false\)/);
  assert.match(spec, /timestampVisible\)\.toBe\(true\)/);
  assert.match(spec, /timeWaveformOverlap\)\.toBe\(false\)/);
  assert.match(
    spec,
    /approved saved-loop two-row layout keeps the timeline below the timestamp row[\s\S]*toBeGreaterThanOrEqual\(compactLayout\.topRowBounds\.y \+ compactLayout\.topRowBounds\.height\)/,
  );
  assert.match(
    spec,
    /saved-loop timestamp row must finish before the waveform timeline begins[\s\S]*toBeLessThanOrEqual\(compactLayout\.timelineBounds\.y\)/,
  );
  assert.match(
    spec,
    /lowering the saved-loop timeline must keep it inside the compact player main area[\s\S]*toBeLessThanOrEqual\(compactLayout\.mainBounds\.y \+ compactLayout\.mainBounds\.height \+ 1\)/,
  );
  assert.doesNotMatch(spec, /playCenterY - compactLayout\.timelineCenterY/);
  assert.match(spec, /selectionStartErrorPixels\)\.toBeLessThanOrEqual\(1\)/);
  assert.match(spec, /selectionEndErrorPixels\)\.toBeLessThanOrEqual\(1\)/);
  assert.match(spec, /selectionLeftFraction\)[\s\S]*startHandleFraction/);
  assert.match(spec, /selectionRightFraction\)[\s\S]*endHandleFraction/);
});

test('loop action production path exposes the persistent enabled and engaged pod contract', () => {
  const controls = read('music_app/static/js/runtime/loop-range-controls.js');
  const player = read('music_app/static/js/runtime/player-loop-playback.js');
  const utility = read('music_app/static/js/runtime/utility-loop-playback.js');
  const template = read('music_app/templates/index.html');
  const playbackControlMacro = read('music_app/templates/partials/playback-control-cluster.html');
  const css = read('music_app/static/css/runtime/non-album-and-player.css');

  assert.match(controls, /data-loop-action-pod/);
  assert.match(controls, /data-loop-action-divider/);
  assert.match(controls, /enabled\s*=\s*(?:true|false)/);
  assert.match(controls, /data-loop-action-engaged/);
  assert.match(controls, /pointerenter[^]*pointerleave[^]*focusin[^]*focusout/);
  assert.match(controls, /Start playing the track to edit the loop/);
  assert.match(player, /Boolean\(getPlayerPlaybackSnapshot\(\)\.src\s*\|\|\s*state\.player\.current\?\.src\)/);
  assert.match(utility, /mountLoopEditActionControl\s*\(\s*\{[^]*enabled:\s*true/);
  assert.match(
    playbackControlMacro,
    /<span class="loop-play-control-actions player-loop-actions"[^>]*data-loop-action-mount="\{\{ owner_id \}\}"[^>]*data-loop-action-owner="\{\{ owner_id \}\}"[^>]*>\s*<\/span>/,
  );
  assert.match(template, /playback_control_cluster\('expanded-player', owner_id='global-player'\)/);
  assert.doesNotMatch(css, /\.loop-edit-action:disabled\s*\{[^}]*cursor:\s*(?:wait|progress)/s);
});

test('loop player production markup keeps waveform identities and one timestamp per player', () => {
  const player = read('music_app/static/js/runtime/player-loop-playback.js');
  const utility = read('music_app/static/js/runtime/utility-loop-playback.js');
  const builder = read('music_app/static/js/runtime/utility-list-builders.js');
  const template = read('music_app/templates/index.html');
  const css = read('music_app/static/css/runtime/non-album-and-player.css');

  assert.doesNotMatch(player, /drawCombinedLoopWaveform\s*\(/);
  assert.match(utility, /drawCombinedLoopWaveform\s*\(/);
  assert.doesNotMatch(template, /data-loop-range-time=/);
  assert.equal((template.match(/id="player-time"/g) || []).length, 1);
  assert.match(builder, /data-loop-pitch-value>0 pst<\/span>/);
  assert.equal((builder.match(/data-loop-time=/g) || []).length, 1);
  assert.doesNotMatch(builder, /data-loop-range-times|data-loop-range-time=/);
  assert.doesNotMatch(css, /\.player-timeline-wrap\.is-waveform(?:\.is-looping)?\s+\.player-timeline\s*\{[^}]*opacity:\s*0\.0[0-9]/s);
  assert.doesNotMatch(utility, /elements\.timeline\.hidden\s*=\s*editor\.active/);
});

test('compact-player Appearance helper enters the owning Player and Seekbar page before selecting a style', () => {
  const actions = read('tests/e2e/actions/utilityAppearanceActions.js');
  const start = actions.indexOf('async saveCompactPlayerStyle(');
  const end = actions.indexOf('\n  async openSection(', start);
  assert.ok(start >= 0 && end > start, 'Expected the compact-player Appearance action helper.');
  const helper = actions.slice(start, end);

  assert.match(
    helper,
    /compactPlayerStyle\.buttons\.count\(\)\s*===\s*0[^]*await this\.openSection\('seekbar'\)/,
    'the shared compact-player control is owned by Player & Seekbar, not the Main elements landing page',
  );
  assert.match(
    helper,
    /documentRoot[^]*data-compact-player-style[^]*if \(alreadySaved\)/,
    'an already-saved compact-player style must remain an idempotent action',
  );
});


test('cover lookup observes exact displayed blob bytes without a network response', async () => {
  const { readDisplayedBlobBytes } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href);
  const vm = require('node:vm');
  class Image {}
  const element = Object.assign(new Image(), {
    currentSrc: 'blob:http://127.0.0.1:4173/exact-displayed', complete: true, naturalWidth: 480,
    isConnected: true, getBoundingClientRect: () => ({ width: 240, height: 240 }),
    getAttribute: () => '/cover?path=fixture&v=upgraded', hasAttribute: () => false,
  });
  const expected = { currentSrc: element.currentSrc, productionSrc: element.getAttribute(), hasVisualState: false };
  const requests = [];
  const observe = vm.runInNewContext(`(${readDisplayedBlobBytes.toString()})`, {
    HTMLImageElement: Image, URL, location: { origin: 'http://127.0.0.1:4173' }, Uint8Array,
    fetch: async (url, options) => {
      requests.push({ url, mode: options.mode });
      return { ok: true, arrayBuffer: async () => Uint8Array.from([11, 23, 47, 255]).buffer };
    },
  });
  assert.deepEqual(Array.from(await observe(element, expected)), [11, 23, 47, 255]);
  assert.deepEqual(requests, [{ url: expected.currentSrc, mode: 'same-origin' }]);
});

for (const failure of ['network-url', 'foreign-blob', 'source-before', 'source-after', 'revision-after', 'decode-after', 'detached-after', 'hidden-after', 'read-error']) {
  test(`cover lookup displayed blob observation rejects ${failure}`, async () => {
    const { readDisplayedBlobBytes } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/coverLookupActions.js')).href);
    const vm = require('node:vm');
    class Image {}
    let productionSrc = '/cover?path=fixture&v=upgraded';
    const element = Object.assign(new Image(), {
      currentSrc: 'blob:http://127.0.0.1:4173/exact-displayed', complete: true, naturalWidth: 480,
    isConnected: true, getBoundingClientRect: () => ({ width: 240, height: 240 }),
      getAttribute: () => productionSrc, hasAttribute: () => false,
    });
    if (failure === 'network-url') element.currentSrc = 'http://127.0.0.1:4173/cover?path=fixture';
    if (failure === 'foreign-blob') element.currentSrc = 'blob:https://foreign.invalid/id';
    const expected = { currentSrc: element.currentSrc, productionSrc, hasVisualState: false };
    if (failure === 'source-before') element.currentSrc += '-changed';
    let reads = 0;
    const observe = vm.runInNewContext(`(${readDisplayedBlobBytes.toString()})`, {
      HTMLImageElement: Image, URL, location: { origin: 'http://127.0.0.1:4173' }, Uint8Array,
      fetch: async () => {
        reads += 1;
        if (failure === 'read-error') throw new Error('blob read failed');
        return { ok: true, arrayBuffer: async () => {
          if (failure === 'source-after') element.currentSrc += '-changed';
          if (failure === 'revision-after') productionSrc += '-changed';
          if (failure === 'decode-after') element.complete = false;
          if (failure === 'detached-after') element.isConnected = false;
          if (failure === 'hidden-after') element.getBoundingClientRect = () => ({ width: 0, height: 0 });
          return Uint8Array.from([11, 23]).buffer;
        } };
      },
    });
    await assert.rejects(observe(element, expected), /blob|changed/i);
    assert.equal(reads, ['network-url', 'foreign-blob', 'source-before'].includes(failure) ? 0 : 1);
  });
}


test('search actions wait for actionable input before Enter submission', async () => {
  const { SearchToolbarActions } = await import(
    pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/searchToolbarActions.js')).href
  );
  const interactions = [];
  const actions = new SearchToolbarActions({
    input: {
      async click() { interactions.push(['focus']); },
      async fill(value) { interactions.push(['fill', value]); },
      async press(key) { interactions.push(['press', key]); },
    },
    applyButton: { async click() { interactions.push(['click']); } },
  });
  await actions.search('Neal Morse', {
    recordSubmissionBoundary() {
      interactions.push(['boundary']);
    },
  });
  assert.deepEqual(interactions, [
    ['focus'],
    ['fill', 'Neal Morse'],
    ['boundary'],
    ['press', 'Enter'],
  ]);
});

test('search actions record the submission boundary before clicking Apply', async () => {
  const { SearchToolbarActions } = await import(
    pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/searchToolbarActions.js')).href
  );
  const interactions = [];
  const actions = new SearchToolbarActions({
    input: {
      async click() { interactions.push(['focus']); },
      async fill(value) { interactions.push(['fill', value]); },
    },
    applyButton: {
      async click() { interactions.push(['click']); },
    },
  });

  await actions.search('Neal Morse', {
    clickApply: true,
    recordSubmissionBoundary() {
      interactions.push(['boundary']);
    },
  });
  assert.deepEqual(interactions, [
    ['focus'],
    ['fill', 'Neal Morse'],
    ['boundary'],
    ['click'],
  ]);
});

test('album cover checkpoint accepts coherent production blobs and rejects stale display sources', async () => {
  const { AlbumCard } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/albumCard.js')).href);
  const productionSrc = 'http://localhost/cover/albumCoverReference000?size=480&v=revision';
  const blobSrc = 'blob:http://localhost/displayed-cover';
  for (const [label, overrides, expected] of [
    ['production blob', {}, true],
    ['stale rendered source', { currentSrc: 'blob:http://localhost/previous-cover' }, false],
    ['foreign blob', { src: 'blob:http://elsewhere/displayed-cover', currentSrc: 'blob:http://elsewhere/displayed-cover' }, false],
    ['uncommitted image', { visualState: 'pending' }, false],
    ['missing production identity', { productionSrc: '' }, false],
    ['wrong production origin', { productionSrc: 'http://elsewhere/cover/albumCoverReference000' }, false],
    ['non-cover production identity', { productionSrc: 'http://localhost/unrelated' }, false],
    ['undecoded image', { complete: false }, false],
  ]) {
    const state = { src: blobSrc, currentSrc: blobSrc, productionSrc, visualState: 'ready', complete: true, ...overrides };
    class ImageElement {
      constructor() { this.complete = state.complete; this.naturalWidth = 480; this.currentSrc = state.currentSrc; this.isConnected = true; }
      getBoundingClientRect() { return { width: 200, height: 200 }; }
      getAttribute(name) { return ({ src: state.src, 'data-production-cover-src': state.productionSrc, 'data-cover-visual-state': state.visualState })[name] || null; }
    }
    const checkpoint = await AlbumCard.prototype.readCoverImageReadinessByArtistAndAlbum.call({
      coverImageWithinCardSelector: 'img',
      cardsByArtistAndAlbum: () => ({ first: () => ({ locator: () => ({
        evaluateAll: callback => require('node:vm').runInNewContext(`(${callback.toString()})(images)`, {
          images: [new ImageElement()], HTMLImageElement: ImageElement, URL,
          document: { baseURI: 'http://localhost/' }, location: { origin: 'http://localhost' },
        }),
      }) }) }),
    }, 'Artist', 'Album');
    assert.equal(checkpoint.ready, expected, label);
  }
});


test('paged gallery scroll requires another native wheel after committed extent growth at an unchanged anchor', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { GalleryPage } = await import(moduleUrl);
  const pom = Object.create(GalleryPage.prototype);
  const events = [];
  const waits = [];
  let top = 6226;
  // Use the production galleryScrollSelector getter.
  pom.galleryScroll = { evaluate: async () => ({ scrollTop: top, maxScrollTop: 11272, clientHeight: 755 }) };
  pom.readScrollTop = async () => top;
  pom.waitForPageCondition = async (_predicate, options, args) => {
    waits.push({ options, args });
    events.push('settled');
  };
  const deadline = Date.now() + 5000;
  await pom.waitForGalleryScrollMovement(6226, 1, {
    deadline,
    previousMaxScrollTop: 6226,
    onExtentExpanded: async () => { events.push('native-wheel'); top = 6792; },
  });
  assert.deepEqual(events, ['settled', 'native-wheel', 'settled']);
  assert.equal(waits.length, 2, 'extent growth is progress, never movement success');
  assert.ok(waits.every(wait => wait.options.timeout > 0 && wait.options.timeout <= 5000));
  assert.ok(waits[1].options.timeout <= waits[0].options.timeout, 'keep the original deadline');
});

test('paged gallery extent growth cannot authorize input before committed render ownership settles', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { hasSettledVirtualGalleryRender } = await import(moduleUrl);
  class FakeElement {}
  const gallery = Object.assign(new FakeElement(), { scrollTop: 6226, scrollHeight: 12027, clientHeight: 755 });
  const saved = { document: globalThis.document, HTMLElement: globalThis.HTMLElement, diagnostics: globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ };
  globalThis.document = { querySelector: () => gallery };
  globalThis.HTMLElement = FakeElement;
  globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = {
    latestScroll: { renderGeneration: 2, renderRafOwner: 3, scrollTop: 6226 },
    latestRender: { renderGeneration: 2, renderRafOwner: 0, viewportTop: 6226 },
  };
  try {
    const args = { galleryScrollSelector: '#albums-scroll', priorPosition: 6226, expectedDirection: 1, previousMaxScrollTop: 6226, allowExtentExpansion: true };
    assert.equal(hasSettledVirtualGalleryRender(args), false);
    globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.renderRafOwner = 3;
    assert.equal(hasSettledVirtualGalleryRender(args), true, 'committed expanded extent permits another native input');
    assert.equal(hasSettledVirtualGalleryRender({ ...args, allowExtentExpansion: false }), false, 'strict movement remains unchanged');
    assert.equal(hasSettledVirtualGalleryRender({ ...args, previousMaxScrollTop: 11272 }), false, 'unchanged extent is not progress');
  } finally {
    if (saved.document === undefined) delete globalThis.document; else globalThis.document = saved.document;
    if (saved.HTMLElement === undefined) delete globalThis.HTMLElement; else globalThis.HTMLElement = saved.HTMLElement;
    if (saved.diagnostics === undefined) delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__; else globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = saved.diagnostics;
  }
});

test('paged gallery scroll keeps strict default behavior without an extent callback', async () => {
  const moduleUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;
  const { GalleryPage } = await import(moduleUrl);
  const pom = Object.create(GalleryPage.prototype);
  // Use the production galleryScrollSelector getter.
  let calls = 0;
  pom.waitForPageCondition = async (_predicate, _options, args) => {
    calls += 1;
    assert.notEqual(args.allowExtentExpansion, true);
  };
  await pom.waitForGalleryScrollMovement(6226, 1);
  assert.equal(calls, 1);
});


test('gallery traversal waits for a pending root page before treating the loaded boundary as the end', async () => {
  const { GalleryActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href);
  let pageArrived = false;
  let boundaryWaits = 0;
  const target = { count: async () => pageArrived ? 1 : 0 };
  const actions = new GalleryActions({
    readModeledAlbumDirection: async () => 0,
    sectionByArtistHeading: () => ({ getByRole: () => ({ first: () => target }) }),
    async waitForRootGalleryBoundaryProgress(previous) {
      boundaryWaits += 1;
      assert.equal(previous.maxScrollTop, 600);
      assert.equal(previous.pageCursor, 'next-page');
      pageArrived = true;
    },
  });
  actions.readGalleryScrollState = async () => ({ scrollTop: 600, clientHeight: 600, maxScrollTop: 600, hasMore: true, pageCursor: 'next-page' });
  actions.readAlbumGalleryViewportState = async () => ({ attached: true, intersects: true, scrollDirection: 0 });
  actions.scrollGalleryBy = async () => assert.fail('an in-flight page must settle before another native wheel');
  await actions.scrollToAlbumUnderHeading('Mastodon', 'Crack The Skye Fixture 09');
  assert.equal(boundaryWaits, 1);
});

test('root gallery boundary settlement keeps its original bounded timeout and observes only real page progress', async (t) => {
  const { GalleryPage } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href);
  const owner = {
    galleryScrollSelector: '#albums-scroll',
    async waitForPageCondition(callback, options, args) {
      assert.equal(options.timeout, 5000);
      const gallery = { scrollHeight: 1200, clientHeight: 600 };
      const context = { document: { querySelector: () => gallery }, state: { view: { gallery_page: { has_more: true, next_cursor: 'next-page', revision: 'r1' } } } };
      const predicate = require('node:vm').runInNewContext(`(${callback.toString()})`, context);
      assert.equal(predicate(args), false);
      context.state.view.gallery_page.revision = 'r2';
      assert.equal(predicate(args), true);
      context.state.view.gallery_page.revision = 'r1';
      context.state.view.gallery_page.next_cursor = 'following-page';
      assert.equal(predicate(args), true);
      context.state.view.gallery_page.next_cursor = 'next-page';
      gallery.scrollHeight = 1800;
      assert.equal(predicate(args), true);
      gallery.scrollHeight = 1200;
      context.state.view.gallery_page.has_more = false;
      assert.equal(predicate(args), true);
    },
  };
  // A clock that moves on at every reading: a millisecond passing between two of them took 1 off the 5,000.
  let now = Date.now();
  t.mock.method(Date, 'now', () => { now += 1; return now; });
  await GalleryPage.prototype.waitForRootGalleryBoundaryProgress.call(owner, {
    maxScrollTop: 600, pageCursor: 'next-page', pageRevision: 'r1',
  });
});


test('partial canonical gallery inventory remains unresolved until native traversal finds or exhausts it', async () => {
  const { classifyGalleryAlbumTargetState } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href);
  const snapshot = { expectedArtist: 'Mastodon', expectedAlbum: 'Later album',
    canonicalApplied: true, canonicalInventoryComplete: false,
    canonicalMatch: false, attachedMatch: false };
  assert.deepEqual(classifyGalleryAlbumTargetState(snapshot), {
    status: 'retryable', reason: 'incomplete canonical inventory',
  });
  assert.deepEqual(classifyGalleryAlbumTargetState({ ...snapshot, canonicalMatch: true, attachedMatch: true }), {
    status: 'ready', reason: 'expected album attached',
  });
  assert.throws(() => classifyGalleryAlbumTargetState({ ...snapshot, canonicalInventoryComplete: true }),
    /Settled gallery cannot satisfy/);
});

test('global album absence traverses real root page boundaries within the original deadline', async () => {
  const { GalleryActions } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href);
  const calls = [];
  let scrollTop = 0;
  let complete = false;
  const owner = {
    galleryPage: {
      async readAlbumTargetState() {
        return { busy: false, activeLoader: false, pendingViewTransition: false,
          startupHydrating: false, canonicalApplied: true,
          canonicalInventoryComplete: complete, canonicalMatch: false, attachedMatch: false,
          inputQuery: '', locationQuery: '', expectedQuery: '' };
      },
      async waitForGalleryScrollMovement(prior, direction, options) {
        calls.push('settle');
        assert.equal(prior, 0);
        assert.equal(direction, 1);
        assert.equal(options.deadline, 6000);
      },
      async waitForRootGalleryBoundaryProgress(previous, options) {
        calls.push('page');
        assert.equal(previous.scrollTop, 6000);
        assert.equal(options.deadline, 31000);
        complete = true;
      },
    },
    async readGalleryScrollState() {
      return { scrollTop, clientHeight: 800, maxScrollTop: 6000,
        hasMore: !complete, pageCursor: 'next-page' };
    },
    async scrollGalleryBy(delta) {
      calls.push('wheel');
      assert.equal(delta, 6000, 'Exhaustive absence must reach the loaded native boundary in one wheel action');
      scrollTop = 6000;
    },
  };
  const method = require('node:vm').runInNewContext(
    `(async function ${GalleryActions.prototype.expectAlbumAbsentFromSettledGallery.toString().replace(/^async\s+/u, '')})`,
    {
      Date: { now: () => 1000 },
      expect: {
        poll(read, options) {
          assert.equal(options.timeout, 30000);
          return { async toEqual(expected) {
            let actual;
            for (let attempt = 0; attempt < 4; attempt += 1) {
              actual = await read();
              if (JSON.stringify(actual) === JSON.stringify(expected)) return;
            }
            assert.equal(JSON.stringify(actual), JSON.stringify(expected));
          } };
        },
      },
    },
  );
  await method.call(owner, { artist: 'Mastodon', album: 'Absent album' });
  assert.deepEqual(calls, ['wheel', 'settle', 'page']);
});


test('gallery visibility preserves its caller deadline through partial inventory traversal', async () => {
  const { GalleryActions, classifyGalleryAlbumTargetState } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href);
  const { startLooks } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/helpers/clockScope.js')).href);
  const method = require('node:vm').runInNewContext(
    `(async function ${GalleryActions.prototype.waitForAlbumVisibleUnderHeading.toString().replace(/^async\s+/u, '')})`,
    { Date: { now: () => 1000 }, classifyGalleryAlbumTargetState, startLooks },
  );
  let traversed = false;
  await method.call({
    galleryPage: { async readAlbumTargetState() {
      return { canonicalApplied: true, canonicalInventoryComplete: traversed,
        canonicalMatch: traversed, attachedMatch: traversed };
    } },
    async scrollToAlbumUnderHeading(_artist, _album, options) {
      traversed = true;
      assert.equal(options.deadline, 1100);
      assert.equal(options.timeout, 100);
    },
  }, 'Mastodon', 'Later album', { deadline: 1100 });
  assert.equal(traversed, true);
});


for (const canonicalMatch of [true, false]) {
  test(`partial gallery traversal rechecks canonical membership before success (match: ${canonicalMatch})`, async () => {
    const { GalleryActions, classifyGalleryAlbumTargetState } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href);
    const { startLooks } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/helpers/clockScope.js')).href);
    const method = require('node:vm').runInNewContext(
      `(async function ${GalleryActions.prototype.waitForAlbumVisibleUnderHeading.toString().replace(/^async\s+/u, '')})`,
      { Date: { now: () => 1000 }, classifyGalleryAlbumTargetState, startLooks },
    );
    let reads = 0;
    let traversals = 0;
    const request = method.call({
      galleryPage: { async readAlbumTargetState() {
        reads += 1;
        return { canonicalApplied: true, canonicalInventoryComplete: reads > 1,
          canonicalMatch: reads > 1 && canonicalMatch, attachedMatch: reads > 1 };
      } },
      async scrollToAlbumUnderHeading(_artist, _album, options) {
        traversals += 1;
        assert.equal(options.deadline, 1100);
      },
    }, 'Mastodon', 'Later album', { deadline: 1100 });
    if (canonicalMatch) await request;
    else await assert.rejects(request, /Settled gallery cannot satisfy/);
    assert.equal(traversals, 1);
    assert.equal(reads, 2);
  });
}


test('direct gallery traversal preserves finite deadlines across boundary reconciliation', async () => {
  const { GalleryActions, classifyGalleryAlbumTargetState } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/actions/galleryActions.js')).href);
  for (const supplied of [{ timeout: 100 }, { deadline: 1100 }, {}]) {
    let now = 1000;
    const stop = new Error('boundary inspected');
    const method = require('node:vm').runInNewContext(
      `(async function ${GalleryActions.prototype.scrollToAlbumUnderHeading.toString().replace(/^async\s+/u, '')})`,
      { Date: { now: () => now }, classifyGalleryAlbumTargetState },
    );
    await assert.rejects(method.call({
      galleryPage: {
        sectionByArtistHeading: () => ({ getByRole: () => ({ first: () => ({ count: async () => 0 }) }) }),
        readModeledAlbumDirection: async () => 0,
        readAlbumTargetState: async () => ({ busy: true }),
      },
      async readGalleryScrollState() {
        now = 1050;
        return { scrollTop: 600, maxScrollTop: 600, hasMore: false };
      },
      async waitForAlbumVisibleUnderHeading(_artist, _album, options) {
        assert.equal(options.deadline, supplied.timeout || supplied.deadline ? 1100 : undefined);
        throw stop;
      },
    }, 'Mastodon', 'Later album', { ...supplied, waitAtBoundary: true }), error => error === stop);
  }
});

test('MusicBrainz identity E2E covers native names and every manual resolution path through owned actions', () => {
  const spec = read('tests/e2e/specs/musicbrainzArtistIdentity.spec.js');

  assert.match(spec, /MBD1-07:[\s\S]*native-script names[\s\S]*nativeDdt[\s\S]*nativeAria[\s\S]*readSidebarArtistLabel[\s\S]*readArtistHeadings[\s\S]*readArtistInfoSnapshot/);
  assert.match(spec, /MBD1-11:[\s\S]*enterManualArtistReference/);
  assert.match(spec, /MBD1-12:[\s\S]*readMusicBrainzIdentityTable[\s\S]*expectMusicBrainzAssignmentDisabled[\s\S]*openMusicBrainzCandidate[\s\S]*selectMusicBrainzCandidate/);
  assert.match(spec, /MBD1-13:[\s\S]*readMusicBrainzIdentityTable[\s\S]*keepCurrentMusicBrainzIdentity/);
  assert.match(spec, /MBD1-20:[\s\S]*assignSelectedMusicBrainzIdentity/);
  assert.doesNotMatch(spec, /\.locator\s*\(|\.evaluate\s*\(|page\.route\s*\(/);
});

test('MusicBrainz retry status reads rendered label and value boundaries', () => {
  const actions = read('tests/e2e/actions/utilityProblematicFilesActions.js');
  const start = actions.indexOf('async readMusicBrainzRetryStatus()');
  const method = actions.slice(start, actions.indexOf('async retryMusicBrainzIdentity', start));

  assert.ok(start >= 0);
  assert.match(method, /musicBrainzRetryStatus\.innerText\(\)/);
  assert.doesNotMatch(method, /musicBrainzRetryStatus\.textContent\(\)/);
});

test('Edit Tags duration gates use the shared timing-budget helper', () => {
  const functionalSpec = read('tests/e2e/specs/albumTagRename.spec.js');
  const performanceSpec = read('tests/e2e/syntheticLargeLibrary/editTagsPostEditPerformance.spec.js');

  assert.match(functionalSpec, /defineTimingBudget/);
  assert.match(
    functionalSpec,
    /expectTimingBudget\(\s*expect,\s*Math\.max\(0, lateMedianMs - earlyMedianMs\)/,
  );
  // Its budgets are measures of the timing contract, resolved through the same helper module.
  assert.match(performanceSpec, /CONCURRENT_PROBE_BUDGET = performanceTimingBudget\('edit-tags-post-edit\.concurrentProbeMaximumMs'\)/);
  assert.match(
    performanceSpec,
    /expectTimingBudget\(\s*expect,\s*probe\.durationMs,\s*CONCURRENT_PROBE_BUDGET/,
  );
});

// FTC-ALBUM-DETAILS-031 reads 14 Cover Look Up cards; each read named its file through a new Python
// process and database connection, twice, about 5 s a card, so the case ran out of its 300 s on a busy
// runner. A reference names one file for good, so each is looked up once per test process.
test('cover references are read from the database once per reference', async () => {
  const { createCoverReferences } = await import(pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/coverReferences.js'),
  ).href);
  const queries = [];
  const named = [['RefOne', 'C:/Music/Album/cover.jpg'], ['RefTwo', 'C:/Music/Album/back.jpg']];
  const references = createCoverReferences(async (refs, paths) => {
    queries.push({ refs, paths });
    return named.filter(([reference, coverPath]) => refs.includes(reference) || paths.includes(coverPath));
  });

  for (let pass = 0; pass < 3; pass += 1) {
    assert.equal(await references.coverPathForReference('RefOne'), 'C:/Music/Album/cover.jpg');
  }
  assert.equal(queries.length, 1, 'a card read again names its file without another query');
  // A file's reference is asked each time (a database reset names it anew), and its answer is kept.
  assert.equal(await references.coverReferenceForPath('C:/Music/Album/back.jpg'), 'RefTwo');
  named[1][0] = 'RefTwoAfterReset';
  assert.equal(await references.coverReferenceForPath('C:/Music/Album/back.jpg'), 'RefTwoAfterReset');
  assert.equal(await references.coverPathForReference('RefTwo'), 'C:/Music/Album/back.jpg');
  assert.equal(queries.length, 3);

  // A reference the server has not named is asked again; an empty one never is.
  assert.equal(await references.coverPathForReference('RefNew'), '');
  named.push(['RefNew', 'C:/Music/Album/new.jpg']);
  assert.equal(await references.coverPathForReference('RefNew'), 'C:/Music/Album/new.jpg');
  assert.equal(await references.coverPathForReference(''), '');
  assert.equal(queries.length, 5);
});
