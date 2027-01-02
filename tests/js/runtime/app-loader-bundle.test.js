const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const appJsPath = path.join(repoRoot, 'music_app', 'static', 'app.js');
const runtimeBundlePath = path.join(repoRoot, 'music_app', 'static', 'js', 'runtime-bundle.js');
const {
  RUNTIME_SCRIPT_PATHS,
  buildRuntimeBundle,
} = require(path.join(repoRoot, 'scripts', 'build-runtime-bundle.cjs'));

function normalizeNewlines(value) {
  return String(value).replace(/\r\n/g, '\n');
}

function loadStartupAlbumCardRenderer() {
  const appJs = fs.readFileSync(appJsPath, 'utf8');
  const start = appJs.indexOf('  const isObject =');
  const end = appJs.indexOf('  const extractInitialView =');
  assert.notEqual(start, -1, 'startup helper block must have a stable opening marker');
  assert.notEqual(end, -1, 'startup helper block must have a stable closing marker');
  const context = {
    HTMLImageElement: class {},
    window: {},
  };
  vm.createContext(context);
  vm.runInContext(
    `${appJs.slice(start, end)}\nglobalThis.__buildStartupAlbumCardHtml = buildStartupAlbumCardHtml;`,
    context,
    { filename: appJsPath },
  );
  return context.__buildStartupAlbumCardHtml;
}

const expectedRuntimeOrder = [
  'session-csrf-fetch.js',
  'bootstrap-state.js',
  'startup-metrics-helpers.js',
  'response-state-helpers.js',
  'pending-projection-fetch.js',
  'view-state-helpers.js',
  'browser-navigation-helpers.js',
  'discovery-center-navigation.js',
  'browser-storage-helpers.js',
  'browser-dialog-helpers.js',
  'browser-viewport-helpers.js',
  'browser-scheduling-helpers.js',
  'view-value-helpers.js',
  'markup-format-helpers.js',
  'player-track-source.js',
  'loader-status-helpers.js',
  'status-ui-helpers.js',
  'library-warning-ui.js',
  'notification-ui-helpers.js',
  'render-markup-helpers.js',
  'alert-components.js',
  'hover-label.js',
  'offline-notice.js',
  'album-artbox.js',
  'album-additional-artbox.js',
  'gallery-main-components.js',
  'ratings-and-love.js',
  'gallery-album-types.js',
  'gallery-main-state.js',
  'gallery-card-component.js',
  'album-details-components.js',
  'core-state-and-helpers.js',
  'trigger-anchor.js',
  'search-input.js',
  'gallery-section-draft.js',
  'gallery-lane-drag.js',
  'gallery-section-editor.js',
  'gallery-main-interactions.js',
  'running-line.js',
  'compact-player-helpers.js',
  'player-streaming-decoders.js',
  'player-track-cache.js',
  'player-streaming-engine.js',
  'player-streaming-quality-switch.js',
  'shell-navigation-drawer.js',
  'saved-lists.js',
  'album-top-order.js',
  'account-menu.js',
  'client-preferences-helpers.js',
  'gallery-display-preference-helpers.js',
  'android-bridge-client.js',
  'playback-engine.js',
  'playback-ownership-helpers.js',
  'modal-and-overlay-helpers.js',
  'album-details-cache.js',
  'track-modal-lightbox-helpers.js',
  'player-waveform-peaks.js',
  'loop-range-controls.js',
  'playback-control-cluster.js',
  'loop-edit-session-expiry.js',
  'player-and-waveform.js',
  'gallery-refresh-and-status.js',
  'library-live-events.js',
  'problematic-album-helpers.js',
  'browser-log-history-store.js',
  'utility-log-history-query.js',
  'date-range-picker.js',
  'utility-log-history-ui.js',
  'compact-data-table.js',
  'album-track-table.js',
  'album-track-table-scale.js',
  'utility-list-builders.js',
  'problematic-detail-builders.js',
  'problem-exclusion-mutations.js',
  'library-settings.js',
  'foobar-source.js',
  'cover-lookup-notification-helpers.js',
  'appearance-backgrounds-bridge.js',
  'problematic-files-virtual-list.js',
  'android-settings.js',
  'utility-renderers-and-actions.js',
  'utility-loop-playback.js',
  'tag-editor-reorder.js',
  'rating-choice-dialog.js',
  'utility-loaders-and-cover-lookup.js',
  'cover-lookup-modal-and-drawer.js',
  'preview-move-attention.js',
  'pending-tag-edits.js',
  'save-fold-decisions.js',
  'optimistic-artist-tree.js',
  'musicbrainz-lookups.js',
  'album-research.js',
  'discogs-information.js',
  'album-page-link.js',
  'unmatched-album-detail.js',
  'artist-family-cards.js',
  'artist-biography.js',
  'musicbrainz-album-info.js',
  'song-info.js',
  'musicbrainz-contributions.js',
  'musicbrainz-corrections.js',
  'edits-queue-filter.js',
  'musicbrainz-tag-warnings.js',
  'tag-editor-musicbrainz-hints.js',
  'tag-editor-and-optimistic-updates.js',
  'player-saved-tokens.js',
  'player-state-persistence-helpers.js',
  'player-listen-outbox.js',
  'player-listen-session-helpers.js',
  'gallery-cover-preview-cache.js',
  'gallery-cover-load-scheduler.js',
  'virtual-artist-grid.js',
  'player-loop-playback.js',
  'compact-player-controller.js',
  'player-browser-playback-integration.js',
  'track-modal-and-gallery.js',
  'bootstrap-utility-event-handlers.js',
  'bootstrap-gallery-event-handlers.js',
  'mobile-navigation.js',
  'gallery-return-place.js',
  'in-page-tabs.js',
  'mobile-home.js',
  'bootstrap-event-handlers.js',
  'bootstrap-init.js',
];

test('app entry owns the 50 percent startup milestone', () => {
  const appJs = fs.readFileSync(appJsPath, 'utf8');
  assert.match(
    appJs,
    /pushStartupMark\('app_entry_started',[\s\S]*?AlbumHavenStartupProgress\?\.show\(50\)/,
  );
});

test('app loader fetches one generated runtime bundle instead of individual runtime modules', () => {
  const appJs = fs.readFileSync(appJsPath, 'utf8');
  const bundleJs = fs.readFileSync(runtimeBundlePath, 'utf8');

  assert.deepEqual(
    RUNTIME_SCRIPT_PATHS,
    expectedRuntimeOrder.map((fileName) => `js/runtime/${fileName}`),
  );
  assert.equal(normalizeNewlines(bundleJs), normalizeNewlines(buildRuntimeBundle()));
  assert.doesNotMatch(buildRuntimeBundle(), /\r/, 'generated runtime bundle must use LF line endings');
  assert.match(appJs, /const runtimeAssetVersion = encodeURIComponent\(/);
  assert.match(appJs, /const runtimeBundlePath = `js\/runtime-bundle\.js\$\{runtimeAssetVersion/);
  assert.doesNotMatch(appJs, /const scriptPaths = \[/);
  assert.doesNotMatch(appJs, /Promise\.all\(scriptPaths\.map/);
  assert.equal((appJs.match(/window\.fetch\(/g) || []).length, 2);
  assert.equal(Number(appJs.match(/bundledScriptCount: (\d+)/)?.[1]), RUNTIME_SCRIPT_PATHS.length);

  let previousIndex = -1;
  for (const fileName of expectedRuntimeOrder) {
    assert.doesNotMatch(appJs, new RegExp(`'js/runtime/${fileName.replaceAll('.', '\\.')}'`));
    const marker = `// BEGIN js/runtime/${fileName}`;
    const index = bundleJs.indexOf(marker);
    assert.notEqual(index, -1, `missing ${marker}`);
    assert.ok(index > previousIndex, `${fileName} should appear after the previous runtime module`);
    previousIndex = index;
  }

  assert.match(bundleJs, /runtime_boot_complete/);
  assert.match(
    bundleJs,
    /\/\/ BEGIN js\/runtime\/player-streaming-engine\.js[\s\S]*\/\/ END js\/runtime\/player-streaming-engine\.js/,
  );
  assert.ok(
    bundleJs.indexOf('// BEGIN js/runtime/core-state-and-helpers.js')
      < bundleJs.indexOf('// BEGIN js/runtime/player-streaming-engine.js'),
  );
  assert.ok(
    bundleJs.indexOf('// BEGIN js/runtime/player-streaming-engine.js')
      < bundleJs.indexOf('// BEGIN js/runtime/shell-navigation-drawer.js'),
  );
  assert.ok(
    bundleJs.indexOf('// BEGIN js/runtime/player-waveform-peaks.js')
      < bundleJs.indexOf('// BEGIN js/runtime/loop-range-controls.js'),
    'waveform peaks must load before the shared loop controls',
  );
  assert.ok(
    bundleJs.indexOf('// BEGIN js/runtime/loop-range-controls.js')
      < bundleJs.indexOf('// BEGIN js/runtime/playback-control-cluster.js'),
    'shared loop controls must load before the playback-control renderer',
  );
  assert.ok(
    bundleJs.indexOf('// BEGIN js/runtime/playback-control-cluster.js')
      < bundleJs.indexOf('// BEGIN js/runtime/loop-edit-session-expiry.js'),
    'the playback-control renderer must load before loop edit session expiry and consumers',
  );
  assert.ok(
    bundleJs.indexOf('// BEGIN js/runtime/loop-edit-session-expiry.js')
      < bundleJs.indexOf('// BEGIN js/runtime/player-and-waveform.js'),
    'loop edit session expiry must load before player integrations',
  );
  assert.ok(
    bundleJs.indexOf('// BEGIN js/runtime/bootstrap-event-handlers.js')
      < bundleJs.indexOf('// BEGIN js/runtime/bootstrap-init.js'),
  );
  assert.doesNotMatch(appJs, /cached_preview/);
  assert.doesNotMatch(bundleJs, /cached_preview/);
  for (const runtimePath of RUNTIME_SCRIPT_PATHS) {
    const runtimeSource = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', runtimePath), 'utf8');
    assert.doesNotMatch(runtimeSource, /cached_preview/, `${runtimePath} must use the current startup preview contract`);
  }
});

test('startup album covers stay presentation-hidden until native decoded readiness', () => {
  const appJs = fs.readFileSync(appJsPath, 'utf8');

  assert.match(appJs, /data-cover-visual-state="pending" aria-hidden="true"/);
  assert.match(appJs, /handleStartupAlbumCoverImageLoad\(this\)/);
  assert.match(appJs, /imageElement\.complete/);
  assert.match(appJs, /imageElement\.naturalWidth/);
  assert.match(appJs, /imageElement\.dataset\.coverVisualState = 'ready'/);
  assert.match(appJs, /imageElement\.removeAttribute\('aria-hidden'\)/);
  assert.match(appJs, /loadedCoverRef === coverRef/);
  assert.match(appJs, /delete getFailedStartupCoverRefs\(\)\[coverRef\]/);
  assert.match(appJs, /cover-placeholder cover-placeholder-blank/);
});

test('startup and runtime covers preserve the server-authored production cache identity', () => {
  const appJs = fs.readFileSync(appJsPath, 'utf8');
  const bundleJs = fs.readFileSync(runtimeBundlePath, 'utf8');

  assert.match(appJs, /album\?\.cover_preview_url/);
  assert.match(appJs, /return canonicalPreviewUrl/);
  assert.match(appJs, /rememberStartupCoverUrls\(initialView\)/);
  assert.match(bundleJs, /album\?\.cover_preview_url/);
  assert.match(bundleJs, /rememberedStartupUrls\.get\(localCoverRef\)/);
  assert.match(bundleJs, /startupPreviewUrl && !state\.coverRefreshTokens\[localCoverRef\]/);
});

test('startup fallback album cards render ten app-owned rating positions without inventing zero', () => {
  const buildStartupAlbumCardHtml = loadStartupAlbumCardRenderer();
  const ratedMarkup = buildStartupAlbumCardHtml({
    key: 'rated',
    name: 'Rated',
    album_artist: 'Rating Artist',
    album_rating: 4,
    tag_album_rating: 9,
    album_preference: { rating: 6 },
  });
  const unratedMarkup = buildStartupAlbumCardHtml({
    key: 'unrated',
    name: 'Unrated',
    album_artist: 'Rating Artist',
    album_rating: 8,
    tag_album_rating: 9,
  });

  assert.match(ratedMarkup, /<div class="stars" role="img" aria-label="Album rating 6\/10">/);
  assert.match(ratedMarkup, /<div class="rating-text">6\/10<\/div>/);
  assert.equal((ratedMarkup.match(/class="star filled"/g) || []).length, 6);
  assert.equal((ratedMarkup.match(/&#9733;/g) || []).length, 6);
  assert.equal((ratedMarkup.match(/&#9734;/g) || []).length, 4);

  assert.match(unratedMarkup, /<div class="stars" role="img" aria-label="Album unrated">/);
  assert.equal((unratedMarkup.match(/class="star filled"/g) || []).length, 0);
  assert.equal((unratedMarkup.match(/&#9733;/g) || []).length, 0);
  assert.equal((unratedMarkup.match(/&#9734;/g) || []).length, 10);
  assert.doesNotMatch(unratedMarkup, /class="rating-text"|0\/10/);
});

test('startup album cards prefer presentation-only title and year values', () => {
  const buildStartupAlbumCardHtml = loadStartupAlbumCardRenderer();
  const markup = buildStartupAlbumCardHtml({
    key: 'lost-season-3',
    name: 'Lost, Season 3: Original Television Soundtrack',
    display_name: 'Lost: Season 3 (Original Television Soundtrack)',
    album_artist: 'Michael Giacchino',
    year: '2008-05-06',
    display_year: '2008',
  });

  assert.match(markup, /Lost: Season 3 \(Original Television Soundtrack\)/);
  assert.doesNotMatch(markup, /Lost, Season 3: Original Television Soundtrack/);
  assert.match(markup, /class="album-year">2008<\/div>/);
  assert.doesNotMatch(markup, /2008-05-06/);
});

// Owner 2026-12-09: a load that finished showed "Unable to load the library" and Reload. The bundle ran
// from the page's own script tag and app.js ran it again, which throws "Identifier ... has already been
// declared". app.js runs the bundle only when nothing else does, and at most once.
async function runAppLoader({ pageScriptSrcs }) {
  const appended = [];
  const failures = [];
  const requests = [];
  const flush = () => new Promise((resolve) => setImmediate(resolve));
  const document = {
    currentScript: { src: 'http://app.test/static/app.js?v=1' },
    scripts: pageScriptSrcs.map((src) => ({ getAttribute: (name) => (name === 'src' ? src : null) })),
    querySelector: () => null,
    getElementById: () => null,
    createElement: () => ({}),
    head: { appendChild: (element) => { appended.push(element); } },
  };
  const window = {
    location: { origin: 'http://app.test', search: '', href: 'http://app.test/' },
    performance: { now: () => 0 },
    addEventListener() {},
    removeEventListener() {},
    AlbumHavenStartupProgress: { show() {}, fail: (options) => { failures.push(options); return Promise.resolve(); } },
    fetch: async (url) => {
      requests.push(String(url));
      if (String(url).includes('/bootstrap-data')) {
        return { ok: true, json: async () => ({ initial_view: {}, bootstrap: {} }) };
      }
      return { ok: true, text: async () => '/* runtime bundle */' };
    },
  };
  vm.runInNewContext(fs.readFileSync(appJsPath, 'utf8'), {
    window, document, URL, console, HTMLElement: class {}, HTMLImageElement: class {},
  });
  for (let turn = 0; turn < 10; turn += 1) await flush();
  return { appended, failures, requests };
}

test('app.js never runs the runtime bundle a second time when the page loads it itself', async () => {
  const run = await runAppLoader({ pageScriptSrcs: ['/static/app.js?v=1', '/static/js/runtime-bundle.js?v=1'] });
  assert.deepEqual(run.appended, [], 'the page script tag already runs the bundle');
  assert.deepEqual(run.failures, [], 'no startup failure is reported');
  assert.equal(run.requests.some((url) => url.includes('runtime-bundle.js')), false);
});

test('app.js runs the runtime bundle once when the page does not load it', async () => {
  const run = await runAppLoader({ pageScriptSrcs: ['/static/app.js?v=1'] });
  assert.equal(run.appended.length, 1);
  assert.match(run.appended[0].text, /runtime bundle/);
  assert.deepEqual(run.failures, []);
});
