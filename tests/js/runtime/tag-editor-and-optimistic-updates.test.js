const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { loadPendingProjectionFetch } = require('../helpers/pending-projection-fetch');
const ButtonComponent = require(path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'button-component.js',
));

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'tag-editor-and-optimistic-updates.js',
);
const helperSource = fs.readFileSync(path.join(path.dirname(helperPath), 'in-page-tabs.js'), 'utf8')
  + '\n' + fs.readFileSync(path.join(path.dirname(helperPath), 'rating-choice-dialog.js'), 'utf8')
  + '\n' + fs.readFileSync(path.join(path.dirname(helperPath), 'player-track-source.js'), 'utf8')
  + '\n' + vm.runInNewContext(
    fs.readFileSync(path.join(path.dirname(helperPath), 'album-track-table.js'), 'utf8')
      + '\nmatchesAlbumTrackSearch',
  ).toString()
  + '\n' + fs.readFileSync(helperPath, 'utf8');
const utilityLoaderSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'utility-loaders-and-cover-lookup.js'),
  'utf8',
);
const utilityHandlerSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'bootstrap-utility-event-handlers.js'),
  'utf8',
);

test('openTagEditor hydrates an album on mobile', () => {
  const pending = new Map();
  const context = vm.createContext({
    isMobileClient: () => true,
    getTagEditorElements: () => ({ overlay: {} }),
    bindOverlayPointerOrigin() {},
    albumRequiresHydration: album => album.preview_only === true,
    getAlbumRequestKey: album => album.key,
    loadTrackModalAlbumDetails: key => new Promise(resolve => pending.set(key, resolve)),
    showRepairAlert() {},
  });
  vm.runInContext(helperSource, context);

  context.openTagEditor({ key: 'mobile', preview_only: true }, { tracksMode: 'all' });

  assert.equal(pending.has('mobile'), true);
});

test('summary tag editor hydrates only the latest requested album and preserves permission', async () => {
  const pending = new Map();
  const opened = [];
  const context = vm.createContext({
    getTagEditorElements: () => ({ overlay: {} }),
    bindOverlayPointerOrigin() {},
    getTagEditorTracks: () => [],
    orderAlbumTracks: tracks => tracks,
    albumRequiresHydration: album => album.preview_only === true,
    getAlbumRequestKey: album => album.key,
    loadTrackModalAlbumDetails: key => new Promise(resolve => pending.set(key, resolve)),
    showRepairAlert() {},
  });
  vm.runInContext(helperSource, context);
  const open = context.openTagEditor;
  const first = open({ key: 'first', preview_only: true }, { tracksMode: 'all' });
  const second = open({ key: 'second', preview_only: true }, { tracksMode: 'all' });
  context.openTagEditor = (album, options) => opened.push({ album, options });
  const allowed = { key: 'second', allowed_actions: { 'library.files.edit_tags': true } };
  pending.get('second')(allowed);
  await second;
  pending.get('first')({ ...allowed, key: 'first' });
  await first;
  assert.equal(opened.length, 1);
  assert.equal(opened[0].album, allowed);
  assert.equal(opened[0].options.tracksMode, 'all');
  const denied = open({ key: 'denied', preview_only: true });
  pending.get('denied')({ key: 'denied', allowed_actions: {} });
  await denied;
  assert.equal(opened.length, 1);
});

// Owner 2026-12-07: the card Edit Tags was opened from keeps its hover frame until the editor closes.
test('Edit Tags opened from a gallery card frames that card until it closes or fails to open', async () => {
  const pending = new Map();
  const surfaces = [];
  const overlay = { hidden: true };
  const context = vm.createContext({
    getTagEditorElements: () => ({ overlay }),
    bindOverlayPointerOrigin() {},
    getTagEditorTracks: () => [],
    orderAlbumTracks: tracks => tracks,
    albumRequiresHydration: album => album.preview_only === true,
    getAlbumRequestKey: album => album.key,
    loadTrackModalAlbumDetails: key => new Promise(resolve => pending.set(key, resolve)),
    showRepairAlert() {},
    setAlbumCardSurface: (surface, key = '') => surfaces.push([surface, key]),
    document: { getElementById: () => null, body: { classList: { remove() {} } } },
    state: { tagEditor: {} },
  });
  vm.runInContext(helperSource, context);

  // Framed from the click, before its details load; a denied album gives the frame up.
  const denied = context.openTagEditor({ key: 'denied', preview_only: true }, { originCardKey: 'denied-card' });
  assert.deepEqual(surfaces, [['tag-editor', 'denied-card']]);
  pending.get('denied')({ key: 'denied', allowed_actions: {} });
  await denied;
  assert.deepEqual(surfaces.at(-1), ['tag-editor', '']);
  // An album with nothing to edit never opens, so its card is not framed.
  context.openTagEditor({ key: 'empty' }, { originCardKey: 'empty-card' });
  assert.deepEqual(surfaces.slice(-2), [['tag-editor', 'empty-card'], ['tag-editor', '']]);
  // Opened from Album Details or a utility, Edit Tags frames no card of its own.
  context.openTagEditor({ key: 'utility' });
  assert.deepEqual(surfaces.at(-1), ['tag-editor', '']);
  surfaces.length = 0;
  context.closeTagEditor();
  assert.deepEqual(surfaces, [['tag-editor', '']]);
});

test('openTagEditor keys a pathless CUE track by its opaque logical identity', () => {
  const cueTrack = { cue_segment_ref: 'cue:logical-track', title: 'Logical CUE track' };
  const overlay = { hidden: true, setAttribute() {} };
  const context = vm.createContext({
    state: { tagEditor: {} },
    document: {
      body: { classList: { add() {} } },
      getElementById() { return null; },
    },
    getTagEditorElements: () => ({ overlay, list: {}, form: {}, applyButton: {} }),
    bindOverlayPointerOrigin() {},
    albumRequiresHydration: () => false,
    getTagEditorTracks: () => [cueTrack],
    orderAlbumTracks: tracks => tracks,
    getTagEditorTrackIdentity: track => String(track.cue_segment_ref || track.path || ''),
    getTrackTagInitialValues: track => ({ title: track.title }),
    claimTagEditViewMutation: () => null,
    settleTagEditViewMutation() {},
    scheduleBrowserAnimationFrame() {},
  });
  vm.runInContext(helperSource, context);

  context.openTagEditor({ name: 'CUE Album', tracks: [cueTrack] }, { tracksMode: 'all' });

  assert.deepEqual(Array.from(context.state.tagEditor.selectedPaths), ['cue:logical-track']);
  assert.equal(context.state.tagEditor.anchorPath, 'cue:logical-track');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.tagEditor.values)), {
    'cue:logical-track': { title: 'Logical CUE track' },
  });
});

test('CUE editor loads path-free structure into the existing Tag Editor session', async () => {
  const context = vm.createContext({
    fetch: async (url) => {
      assert.equal(url, '/utilities/cue-editor?cue_segment_ref=cue%3Atrack-1');
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            base_revision_sha256: 'a'.repeat(64),
            can_restore_source: true,
            writes_source: true,
            tracks: [{
              cue_segment_ref: 'cue:track-1',
              title: 'Track One',
              cue_structure: {
                base_revision_sha256: 'a'.repeat(64),
                start_frame: 0,
                end_frame: 900,
                internal_indexes: [],
              },
            }],
          };
        },
      };
    },
    renderTagEditor() {},
  });
  vm.runInContext(helperSource, context);
  const session = {
    tracks: [{ cue_segment_ref: 'cue:track-1', title: 'Track One' }],
    activeView: 'tags',
  };
  context.state = { tagEditor: session };

  await context.loadCueEditorState(session);

  assert.equal(session.cueLoaded, true);
  assert.equal(session.canRestoreCueSource, true);
  assert.equal(session.cueWritesSource, true);
  assert.equal(session.tracks[0].cue_structure.start_frame, 0);
  assert.equal('path' in session.tracks[0], false);
});

test('CUE structure apply uses the shared correction endpoint and keeps the revision', async () => {
  const requests = [];
  const context = vm.createContext({
    fetch: async (url, options) => {
      requests.push({ url, body: JSON.parse(options.body) });
      return { ok: true, async json() { return { ok: true, correction_id: 9 }; } };
    },
  });
  vm.runInContext(helperSource, context);

  await context.submitCueStructureCorrection({
    cue_segment_ref: 'cue:track-2',
    base_revision_sha256: 'a'.repeat(64),
    start_frame: 1050,
  });

  assert.deepEqual(requests, [{
    url: '/utilities/cue-corrections',
    body: {
      action: 'apply',
      kind: 'boundary',
      cue_segment_ref: 'cue:track-2',
      base_revision_sha256: 'a'.repeat(64),
      start_frame: 1050,
    },
  }]);
});

test('pathless CUE metadata applies through database corrections instead of media writes', async () => {
  const requests = [];
  const context = vm.createContext({
    fetch: async (url, options) => {
      requests.push({ url, body: JSON.parse(options.body) });
      return { ok: true, async json() { return { ok: true, correction_id: 10 }; } };
    },
  });
  vm.runInContext(helperSource, context);

  await context.submitCueMetadataCorrection({
    cue_segment_ref: 'cue:track-1',
    base_revision_sha256: 'a'.repeat(64),
    fields: { title: 'Corrected title' },
  });

  assert.deepEqual(requests[0], {
    url: '/utilities/cue-corrections',
    body: {
      action: 'apply',
      kind: 'metadata',
      cue_segment_ref: 'cue:track-1',
      base_revision_sha256: 'a'.repeat(64),
      fields: { title: 'Corrected title' },
    },
  });
});
const albumUiComponentSources = [
  'gallery-main-components.js',
  'gallery-card-component.js',
  'alert-components.js',
  'album-artbox.js',
  'album-details-components.js',
  'compact-data-table.js',
  'player-track-source.js', 'album-track-table.js',
].map((filename) => ({
  filename,
  source: fs.readFileSync(path.join(
    __dirname,
    '..',
    '..',
    '..',
    'music_app',
    'static',
    'js',
    'runtime',
    filename,
  ), 'utf8'),
}));
const primaryModalsTemplate = fs.readFileSync(path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'templates',
  'partials',
  'primary-modals.html',
), 'utf8');

test('Edit Tags exposes separate total-disc and disc-title fields', () => {
  assert.match(primaryModalsTemplate, /data-tag-field="total_discs"/);
  assert.match(primaryModalsTemplate, /data-tag-field="disc_subtitle"/);
});

test('Edit Tags reuses its dialog, list, footer, shared tabs, and alert host for CUE structure', () => {
  assert.equal((primaryModalsTemplate.match(/id="tag-editor-modal"/g) || []).length, 1);
  assert.equal((primaryModalsTemplate.match(/id="tag-editor-track-list"/g) || []).length, 1);
  assert.equal((primaryModalsTemplate.match(/id="tag-editor-footer"/g) || []).length, 1);
  assert.match(primaryModalsTemplate, /id="tag-editor-view-tabs"/);
  assert.match(primaryModalsTemplate, /id="tag-editor-cue-alert"/);
  assert.match(primaryModalsTemplate, /id="tag-editor-cue-structure"/);
});

test('a failed CUE structure load shows its error in the CUE alert', () => {
  // Owner 2026-11-17: the CUE views were missing with no explanation because the error alert only showed
  // after a successful load.
  assert.match(utilityLoaderSource, /const showCueAlert = cueLoaded \|\| Boolean\(cueTrack && state\.tagEditor\.cueError\);/);
  assert.match(utilityLoaderSource, /els\.cueAlert\.hidden = !showCueAlert;/);
});

test('Edit Tags reuses the CUE alert to restore a retained external source revision', () => {
  assert.match(utilityLoaderSource, /data-restore-cue-source="1"/);
  assert.match(utilityHandlerSource, /restoreCueCorrection\('source', identity\)/);
});

test('multi-track CUE Apply stores every row before one final source write', () => {
  assert.doesNotMatch(helperSource, /Promise\.all\(corrections\.map/);
  assert.match(helperSource, /write_source: index === corrections\.length - 1/);
});

test('Edit Tags exposes Album Type separately from Edition', () => {
  assert.match(primaryModalsTemplate, /<label>Album Type<input[^>]+data-tag-field="album_type"/);
  assert.match(primaryModalsTemplate, /<label>Edition<input[^>]+data-tag-field="edition"/);
});

function loadHelper(albums, overrides = {}) {
  const context = {
    console,
    ButtonComponent,
    getTagEditorTrackIdentity(track) {
      return String(track?.path || track?.cue_segment_ref || track?.cueSegmentRef || '');
    },
    claimTagEditViewMutation(album, editedPaths, updates) {
      return { album, editedPaths, updates };
    },
    tagEditViewMutationStillOwnsResources() {
      return true;
    },
    settleTagEditViewMutation() {},
    releaseFailedTagEditViewMutation() {},
    getTrackTagInitialValues(track, album) {
      const usesTrackOwnedIdentity = album?.tag_editor_collection === true;
      return {
        artist: usesTrackOwnedIdentity
          ? String(track?.tag_artist ?? track?.artist ?? '')
          : String(track?.tag_artist || track?.artist || album?.album_artist || ''),
        album_artist: usesTrackOwnedIdentity
          ? String(track?.album_artist ?? '')
          : String(track?.album_artist || album?.raw_album_artist || album?.album_artist || track?.artist || ''),
        album: usesTrackOwnedIdentity || Object.prototype.hasOwnProperty.call(track || {}, 'album')
          ? String(track?.album ?? '')
          : String(album?.raw_name || album?.name || ''),
        title: String(track?.title || ''),
        genre: String(track?.genre || ''),
        year: String(track?.year ?? album?.year ?? ''),
        track_number: String(track?.track_number ?? ''),
        disc_number: String(track?.disc_number ?? ''),
        exception_type: String(track?.exception_type || ''),
        edition: String(track?.edition || album?.edition || ''),
        album_rating: Number.isInteger(album?.album_preference?.rating) ? String(album.album_preference.rating) : '',
      };
    },
    state: {
      view: {
        artist_groups: [
          {
            artist: 'Porcupine Tree',
            albums,
          },
        ],
        primary_artist_groups: [],
        family_artist_groups: [],
        ignored_version_keys: [],
        manual_version_links: {},
      },
      gallery: {
        playbackPreferences: {
          albumTopsEndBehavior: 'continue',
          artistPagesEndBehavior: 'stop',
        },
      },
    },
  };
  Object.assign(context, overrides);

  vm.createContext(context);
  loadPendingProjectionFetch(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

test('marking an album version completes without waiting for the canonical gallery refresh', async () => {
  let resolveRefresh;
  let refreshStarted = 0;
  let refreshOptions = null;
  const context = loadHelper([], {
    state: {
      modalReleases: [],
      modalReleaseIndex: 0,
      view: { manual_version_links: {} },
    },
    document: { getElementById: () => null },
    fetch: async () => ({
      ok: true,
      async json() {
        return { ok: true, manual_version_links: { child: 'parent' } };
      },
    }),
    mergeViewPayload(patch) {
      context.state.view = { ...context.state.view, ...patch };
    },
    buildApiUrl: () => '/api/library',
    viewForSearchRefresh: (view) => view,
    fetchAndRender(_url, _push, options) {
      refreshStarted += 1;
      refreshOptions = options;
      return new Promise((resolve) => { resolveRefresh = resolve; });
    },
    scheduleBrowserAnimationFrame(callback) { callback(); },
    scheduleBrowserTimeout(callback) { callback(); },
    showToast() {},
  });

  let saved = false;
  const marking = context.markAlbumVersion('child', 'parent').then(() => { saved = true; });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(saved, true);
  assert.equal(refreshStarted, 1);
  // UI-11 (owner): the gallery updates in the background (mounted, same scroll), never behind the Loading page.
  assert.equal(refreshOptions?.preserveScroll, true);
  assert.equal(context.state.view.manual_version_links.child, 'parent');
  resolveRefresh(true);
  await marking;
});

test('album editions render the same keyboard tab component as Home', () => {
  const context = loadHelper([], { escapeHtml: value => String(value) });
  context.state.modalReleases = [
    { key: 'original', tabLabel: 'Original - 1998' },
    { key: 'remix', tabLabel: 'Anniversary Remix - 2018' },
  ];
  context.state.modalReleaseIndex = 1;
  const tabs = { hidden: true, innerHTML: '', querySelector: () => null };
  context.renderTrackModalTabs({ tabs });
  assert.equal(tabs.hidden, false);
  assert.match(tabs.innerHTML, /class="in-page-tabs"/);
  assert.match(tabs.innerHTML, /role="tablist" aria-label="Album editions"/);
  assert.match(tabs.innerHTML, /data-in-page-tab="1" aria-selected="true" tabindex="0"/);
  assert.match(tabs.innerHTML, /Original - 1998/);
  assert.match(tabs.innerHTML, /Anniversary Remix - 2018/);
});

test('an edition is named by its tab and never by a header label; alone it has one tab', () => {
  const original = {
    key: 'original',
    name: 'Shared Album',
    album_artist: 'Shared Artist',
    year: 1998,
    release_type: 'ALBUM',
    tabLabel: 'Original - 1998',
    cover_ref: 'C:\\Music\\Shared Artist\\Shared Album\\cover.png',
    tracks: [],
  };
  const specialEdition = {
    ...original,
    key: 'special-edition',
    edition: 'Special Edition',
    tabLabel: 'Special Edition - 1998',
  };
  const tabbed = createTrackModalCoverContext({
    albums: [original, specialEdition],
    resolvePreview: async () => ({ displayUrl: 'blob:tabbed-cover', cached: true }),
  });
  tabbed.context.state.modalReleaseIndex = 1;

  tabbed.context.renderTrackModalRelease(specialEdition);

  assert.match(tabbed.elements.tabs.innerHTML, /Special Edition - 1998/);
  assert.match(tabbed.elements.header.innerHTML, /Shared Artist/);
  assert.match(tabbed.elements.header.innerHTML, /1998/);
  assert.match(tabbed.elements.header.innerHTML, /ALBUM/);
  assert.doesNotMatch(tabbed.elements.header.innerHTML, /Special Edition/, 'the header does not name the edition again');

  const standalone = createTrackModalCoverContext({
    albums: [specialEdition],
    resolvePreview: async () => ({ displayUrl: 'blob:standalone-cover', cached: true }),
  });
  standalone.context.renderTrackModalRelease(specialEdition);

  assert.equal(standalone.elements.tabs.hidden, false, 'one edition alone has its tab');
  assert.equal(standalone.elements.tabs.innerHTML.match(/data-in-page-tab=/g).length, 1, 'and only that one');
  assert.match(standalone.elements.tabs.innerHTML, /aria-selected="true"[^>]*>(?:<[^>]+>)*Special Edition - 1998/);
  assert.doesNotMatch(standalone.elements.header.innerHTML, /Special Edition/);

  const plain = createTrackModalCoverContext({
    albums: [original],
    resolvePreview: async () => ({ displayUrl: 'blob:plain-cover', cached: true }),
  });
  plain.context.renderTrackModalRelease(original);
  assert.equal(plain.elements.tabs.hidden, true, 'an album without an edition and without another version has no tab');
  assert.equal(plain.elements.tabs.innerHTML, '');
});

test('the tab shows the edition a corrected title lost before any file is written', () => {
  const album = {
    key: 'corrected', name: 'Quiet Harbour (Deluxe Edition)', display_title: 'Quiet Harbour', display_edition: 'Deluxe Edition',
    album_artist: 'Example Band', year: 1994, release_type: 'ALBUM', cover_ref: 'C:\\Music\\Example\\cover.png', tracks: [],
  };
  const { context, elements } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:corrected-cover', cached: true }),
  });
  context.renderTrackModalRelease(album);
  assert.equal(elements.tabs.hidden, false);
  assert.match(elements.tabs.innerHTML, /Deluxe Edition - 1994/);
  assert.doesNotMatch(elements.header.innerHTML, /Deluxe Edition/);
});

test('re-rendering an unchanged album keeps its header (and Close) in place', () => {
  // The summary render and the hydrated details usually build the same header;
  // rewriting it replaced Close under the pointer and a close click waited ~500 ms.
  const album = {
    key: 'stable', name: 'Stable Album', album_artist: 'Stable Artist', year: 2001,
    release_type: 'ALBUM', cover_path: 'C:\\Music\\Stable\\cover.png', tracks: [],
  };
  const { context, elements } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:stable-cover', cached: true }),
  });
  let html = '';
  let writes = 0;
  let reads = 0;
  Object.defineProperty(elements.header, 'innerHTML', {
    configurable: true,
    get: () => { reads += 1; return html; },
    set: (value) => { writes += 1; html = value; },
  });

  context.renderTrackModalRelease(album);
  assert.equal(reads, 1, 'a written header is read once, to record it');
  context.renderTrackModalRelease({ ...album, tracks: [] });
  assert.equal(writes, 1);
  assert.equal(reads, 2, 'an unchanged header is read once, to compare it');

  context.renderTrackModalRelease({ ...album, year: 2002 });
  assert.equal(writes, 2, 'a changed header still re-renders');
  assert.match(html, /2002/);

  // Closing clears the title in place; reopening the same album must restore it.
  html = '<div class="album-details-header"></div>';
  context.renderTrackModalRelease({ ...album, year: 2002 });
  assert.equal(writes, 3, 'a header edited by another owner is rewritten');
  assert.match(html, /Stable Album/);
});

test("buildPlayerTrackPayload carries the server's track reference into trackId, and none when it gave none", () => {
  const context = loadHelper([]);

  assert.equal(context.buildPlayerTrackPayload({ path: 'C:/Music/One.flac', track_id: 'TrackReference00000001' }).trackId,
    'TrackReference00000001');
  assert.equal('trackId' in context.buildPlayerTrackPayload({ path: 'C:/Music/One.flac' }), false);
});

test('a track with its own artist on a Various Artists album plays under its own artist', () => {
  // "Various Artists" is shown on the album, never scrobbled for a track that has an artist.
  const context = loadHelper([]);
  const album = { name: 'Fixture Sampler', album_artist: 'Various Artists' };

  const own = context.buildPlayerTrackPayload({ path: 'C:/Music/One.flac', title: 'One', artist: 'Fixture Band',
    album_artist: 'Various Artists' }, album);

  assert.equal(own.artist, 'Fixture Band');
  assert.equal(own.albumArtist, 'Various Artists');
});

test('buildPlayerTrackPayload carries numeric duration_seconds into durationSeconds', () => {
  const context = loadHelper([]);

  const payload = context.buildPlayerTrackPayload({
    path: 'C:\\Music\\Timed.flac',
    title: 'Timed',
    duration_seconds: 123.5,
  });

  assert.equal(payload.durationSeconds, 123.5);
});

test('buildPlayerTrackPayload keeps pathless CUE identity in the ordinary queue payload', () => {
  const context = loadHelper([]);
  const payload = context.buildPlayerTrackPayload({
    cue_segment_ref: 'cue:logical-track',
    title: 'Logical CUE track',
  });

  assert.equal(payload.path, 'cue:logical-track');
  assert.equal(payload.cueSegmentRef, 'cue:logical-track');
  assert.equal(payload.src, '/track?cue=cue%3Alogical-track');
});

// FTC-PLAYER-031 (hosted run 48293711616): a press on the queued CUE track that already followed the
// playing one switched the audio, but the player compares the engine's source (the queue's) with the
// pressed one (the button's): named `/track?path=cue%3A...` there, it kept the old song's title until the
// pressed track ended, then jumped to the one after it.
test("a CUE track's play button names the source the player's queue names it by", () => {
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '0:08',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: loadAlbumTrackTableContext().buildAlbumTrackTableHtml,
    document: { documentElement: { getAttribute: () => null } },
  });
  const track = { cue_segment_ref: 'cue:tone-two', title: 'Tone Two', duration_seconds: 8 };

  const markup = context.buildTrackListHtml([track]);

  assert.equal(markup.match(/data-src="([^"]*)"/)[1], context.buildPlayerTrackPayload(track).src);
  assert.match(markup, /data-track-path="cue:tone-two"/);
});

test('track modal play button exposes numeric duration seconds', () => {
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
  });

  const markup = context.buildTrackListHtml([
    {
      path: 'C:\\Music\\Timed.flac',
      title: 'Timed',
      duration_seconds: 180,
    },
  ]);

  assert.match(markup, /data-track-duration-seconds="180"/);
});

test('track modal hands each track row provider sub-section to the track table, never a tag', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const tracks = [8, 9].map((number) => ({
    path: `C:/Music/${number}.flac`, title: `Track ${number}`, track_number: number, disc_number: 1,
    duration_seconds: 180, section: 'From a tag',
  }));
  context.buildTrackListHtml(tracks, {
    track_rows: [
      { path: tracks[0].path, track_number: 8 },
      { path: tracks[1].path, track_number: 9, section: 'Where Pale Lanterns Sleep' },
    ],
    // The album-level list no server sends is not read (one sub-section look).
    track_sections: [{ first_track_path: tracks[0].path, title: 'Not a heading' }],
  });

  assert.deepEqual([...tableConfig.groups[0].tracks].map((track) => track.section), ['', 'Where Pale Lanterns Sleep']);
  assert.ok([...tableConfig.groups[0].tracks].every((track) => !('sectionTitle' in track)));
});

test('another copy of an album shows what the album shows for the same song: a cover, guests and a corrected title', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  // Each file has a path of its own: two songs of one number on different discs are two files.
  const song = (folder, title, number, disc = 1) => ({ path: `Music/${folder}/${disc}-${number}.flac`, title,
    track_number: number, disc_number: disc, duration_seconds: 180 });
  // A corrected title is on the album's own song; its row keeps the tag's.
  const own = [song('One', 'Steel Gate', 1), song('One', 'Own Song', 2),
    { ...song('One', 'Untitled', 3), display_title: 'Lantern Quay' }];
  const album = { tracks: own, track_rows: [
    { path: own[0].path, title: 'Steel Gate', cover_of_artist: 'Ironvale' },
    { path: own[1].path, title: 'Own Song', secondary_artist: 'feat. Solo Voice', secondary_credit: [{ name: 'Solo Voice' }] },
    { path: own[2].path, title: 'Untitled' },
  ] };
  // The copy's files: the same three songs (one with no disc tag, one typed in capitals), a song of another title
  // at a place the album has, and a song the album lacks.
  const copy = [song('Two', 'Steel Gate', 1, 0), song('Two', 'OWN SONG', 2), song('Two', 'Untitled', 3),
    song('Two', 'Other Song', 1, 2), song('Two', 'Hidden Song', 4)];
  const shown = (tracks) => {
    context.buildTrackListHtml(tracks, album);
    return Array.from(tableConfig.groups).flatMap((group) => [...group.tracks])
      .map((item) => [item.title, item.coverOfArtist, item.secondaryArtist, item.secondaryCredit?.[0]?.name || ''].join('|')).sort();
  };

  // Sorted: where a song stands is not this test's subject.
  const ownShown = ['Lantern Quay|||', 'Own Song||feat. Solo Voice|Solo Voice', 'Steel Gate|Ironvale||'];
  assert.deepEqual(shown(own), ownShown);
  assert.deepEqual(shown(copy), ['Hidden Song|||', ...ownShown.slice(0, 1), 'Other Song|||', ...ownShown.slice(1)]);
  // The album's own files as their copy's tab lists them: the same paths, from the copy's list, which carries no
  // corrected title.
  assert.deepEqual(shown(own.map(({ display_title: _shown, ...file }) => file)), ownShown);
  // A song of another title at the same place takes no row.
  assert.deepEqual(shown([song('Two', 'Another Gate', 1)]), ['Another Gate|||']);
  // The album's own rows are not changed by drawing a copy.
  assert.equal(album.track_rows.length, 3);
});

test('Album Details lists tracks at the place the matched edition gives them, before their tags are written', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (title, number, shown = {}) => ({ path: `C:/Music/${number}.flac`, title, track_number: number,
    disc_number: 1, duration_seconds: 180, ...shown });
  // Tagged 1, 2, 3 and 12: the edition swaps 2 and 3 and moves 2 to its second disc; the extra 12 follows as 8.
  const tracks = [track('Opening', 1), track('Closing', 2, { display_track_number: 3, display_disc_number: 2 }),
    track('Middle', 3, { display_track_number: 2 }), track('Extra Song', 12, { display_track_number: 8 })];
  context.buildTrackListHtml(tracks, {});

  const shown = [...tableConfig.groups].map((group) => [group.discNumber,
    [...group.tracks].map((item) => `${item.trackNumber} ${item.title}`)]);
  assert.equal(JSON.stringify(shown), JSON.stringify([[1, ['1 Opening', '2 Middle', '8 Extra Song']], [2, ['3 Closing']]]));
  assert.deepEqual(tracks.map((item) => item.track_number), [1, 2, 3, 12], 'the tags themselves are unchanged');
});

test('playing from Album Details follows the matched edition\'s order it shows', () => {
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    document: { documentElement: null },
  });
  const track = (title, number, shown = {}) => ({ path: `C:/Music/${number}.flac`, title, track_number: number,
    disc_number: 1, duration_seconds: 180, ...shown });
  const album = { key: 'album', name: 'Album', album_artist: 'Band', tracks: [track('Opening', 1),
    track('Closing', 2, { display_track_number: 3 }), track('Middle', 3, { display_track_number: 2 }),
    track('Extra Song', 12, { display_track_number: 8 })] };

  const queue = context.buildQueueTracksForAlbum(album, 'C:/Music/1.flac');
  assert.equal(JSON.stringify(queue.tracks.map((item) => item.title)),
    JSON.stringify(['Opening', 'Middle', 'Closing', 'Extra Song']));
});

test('a main CD plays on into the next main CD in the discs and places Album Details shows', () => {
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    document: { documentElement: null },
  });
  const track = (title, disc, number, shown = {}) => ({ path: `C:/Music/${disc}-${number}.flac`, title,
    track_number: number, disc_number: disc, duration_seconds: 180, ...shown });
  // Tagged CD 1: 1-3, CD 2: 1. The edition moves CD 1's third song to CD 2's second place.
  const album = { key: 'album', name: 'Album', album_artist: 'Band', tracks: [track('One', 1, 1), track('Two', 1, 2),
    track('Moved', 1, 3, { display_disc_number: 2, display_track_number: 2 }), track('Disc Two Opener', 2, 1)] };

  const queue = context.buildQueueTracksForAlbum(album, 'C:/Music/1-1.flac');
  assert.equal(JSON.stringify(queue.tracks.map((item) => item.title)),
    JSON.stringify(['One', 'Two', 'Disc Two Opener', 'Moved']));
  assert.equal(queue.currentIndex, 0);
});

test('Album Details list a broken file proposed for deletion last, under LOCAL ONLY, and the album\'s songs under its name', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (title, number, disc, shown = {}) => ({ path: `C:/Music/${disc}-${number}.flac`, title, track_number: number,
    disc_number: disc, duration_seconds: 180, ...shown });
  const tracks = [track('Opening', 1, 1), track('Prelude Fragment', 2, 1, { duration_seconds: 0, display_local_only: true }),
    track('Closing', 3, 1), track('Second Disc', 1, 2), track('Found Elsewhere', 4, 1)];
  context.buildTrackListHtml(tracks, { name: 'Harbour Lights', track_rows: [
    { path: tracks[4].path, track_number: 4, section: 'LOCAL EXTRAS', local_extra: true }] });

  const shown = [...tableConfig.groups].map((group) => [...group.tracks].map((item) => `${item.title}|${item.section}`));
  assert.equal(JSON.stringify(shown), JSON.stringify([['Opening|Harbour Lights', 'Closing|Harbour Lights'],
    ['Second Disc|Harbour Lights', 'Found Elsewhere|LOCAL EXTRAS', 'Prelude Fragment|LOCAL ONLY']]));

  context.buildTrackListHtml(tracks.filter((item) => !item.display_local_only), { name: 'Harbour Lights', track_rows: [] });
  assert.ok([...tableConfig.groups].every((group) => [...group.tracks].every((item) => item.section === '')),
    'no heading while nothing is listed apart');
});

test('Album Details lists LOCAL EXTRAS once, after the album\'s own songs, whatever their disc and number', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (folder, number, disc) => ({ path: `C:/Music/${folder}/${number}.flac`, title: `${folder} ${number}`,
    track_number: number, disc_number: disc, duration_seconds: 180 });
  // The extras folder is tagged CD 1 and CD 3; the album itself is CD 1 and CD 2.
  const tracks = [track('own', 1, 1), track('extra', 1, 1), track('own', 2, 1), track('extra', 2, 3),
    track('own', 1, 2)];
  const extra = (item) => ({ path: item.path, track_number: item.track_number, section: 'LOCAL EXTRAS', local_extra: true });
  context.buildTrackListHtml(tracks, { track_rows: [extra(tracks[1]), extra(tracks[3])] });

  const shown = [...tableConfig.groups].map((group) => [...group.tracks].map((item) => `${item.title}|${item.section}`));
  assert.deepEqual(shown, [['own 1|', 'own 2|'], ['own 1|', 'extra 1|LOCAL EXTRAS', 'extra 2|LOCAL EXTRAS']]);
  assert.equal(tableConfig.multiDisc, true);
});

test('Album Details numbers every set placed after the album\'s songs on from them, its tags unchanged', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (folder, number) => ({ path: `C:/Music/${folder}/${number}.flac`, title: `${folder} ${number}`,
    track_number: number, disc_number: 1, duration_seconds: 180 });
  // Eight songs of the album's own; a Discogs set, another edition's bonus and a song found nowhere, each tagged from 1.
  const own = [1, 2, 3, 4, 5, 6, 7, 8].map((number) => track('own', number));
  const discogs = [1, 2, 3].map((number) => track('live', number));
  const bonus = track('bonus', 1);
  const found = track('found', 1);
  const set = (item, row) => ({ path: item.path, track_number: item.track_number, ...row });
  const rows = [
    ...discogs.map((item) => set(item, { section: 'EXTRA - Discogs (Live at Lantern Hall)', release_set: true,
      edition_discogs_release_id: 900006 })),
    set(bonus, { section: 'BONUS FROM ANOTHER EDITION', release_set: true,
      edition_release_mbid: '00000000-0000-4000-8000-0000000000c4' }),
    set(found, { section: 'LOCAL EXTRAS', local_extra: true })];
  context.buildTrackListHtml([...own, ...discogs, bonus, found], { track_rows: rows });

  const shown = [...tableConfig.groups].flatMap((group) => [...group.tracks].map((item) => `${item.trackNumber} ${item.title}`));
  assert.deepEqual(shown, ['1 own 1', '2 own 2', '3 own 3', '4 own 4', '5 own 5', '6 own 6', '7 own 7', '8 own 8',
    '9 bonus 1', '10 live 1', '11 live 2', '12 live 3', '13 found 1']);
  assert.deepEqual([...discogs, bonus, found].map((item) => item.track_number), [1, 2, 3, 1, 1], 'tags unchanged');
});

test('Album Details keeps a local-only track between the album\'s songs in its place, labelled; one after them goes under LOCAL EXTRAS', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (number) => ({ path: `C:/Music/own/${number}.flac`, title: `song ${number}`, track_number: number,
    disc_number: 1, duration_seconds: 180 });
  const tracks = [track(1), track(2), track(3), track(4)];
  const extra = (item) => ({ path: item.path, track_number: item.track_number, section: 'LOCAL EXTRAS', local_extra: true });
  context.buildTrackListHtml(tracks, { track_rows: [extra(tracks[1]), extra(tracks[3])] });

  const shown = [...tableConfig.groups].map((group) => [...group.tracks].map((item) => `${item.title}|${item.section}|${Boolean(item.localOnly)}`));
  assert.deepEqual(shown, [['song 1||false', 'song 2||true', 'song 3||false', 'song 4|LOCAL EXTRAS|false']]);
});

test('Album Details shows a joined bonus album as a bonus disc, a headed subsection or closing songs, never inside the main list', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (folder, number) => ({ path: `C:/Music/${folder}/${number}.flac`, title: `${folder} ${number}`,
    track_number: number, disc_number: null, duration_seconds: 180 });
  // Eleven songs of the album's own and a joined bonus album, its files tagged from 1 as the album's own are.
  const own = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11].map((number) => track('own', number));
  const bonus = (count) => Array.from({ length: count }, (_item, index) => track('bonus', index + 1));
  const shown = () => [...tableConfig.groups].map((group) => [group.discLabel,
    [...group.tracks].map((item) => `${item.trackNumber} ${item.title}|${item.section}`)]);
  const main = own.map((item) => `${item.track_number} ${item.title}|`);

  // A. The edition's bonus disc: a disc of its own after the main one, its songs numbered from 1.
  let songs = bonus(4);
  context.buildTrackListHtml([...own, ...songs], { track_rows: songs.map((item) => (
    { path: item.path, edition_disc: { number: 2, title: 'Bonus Disc' } })) });
  assert.deepEqual(shown(), [['', main],
    ['CD 2 \u2022 Bonus Disc', ['1 bonus 1|', '2 bonus 2|', '3 bonus 3|', '4 bonus 4|']]]);
  assert.equal(tableConfig.groups[1].isBonus, true);

  // B. Four loose bonus songs: after the album's eleven, numbered on, under the heading in capitals.
  songs = bonus(4);
  context.buildTrackListHtml([...own, ...songs], { track_rows: songs.map((item) => (
    { path: item.path, section: 'DELUXE EDITION BONUS TRACKS', release_set: true })) });
  assert.deepEqual(shown(), [['', [...main, '12 bonus 1|DELUXE EDITION BONUS TRACKS', '13 bonus 2|DELUXE EDITION BONUS TRACKS',
    '14 bonus 3|DELUXE EDITION BONUS TRACKS', '15 bonus 4|DELUXE EDITION BONUS TRACKS']]]);

  // C. Two loose bonus songs: after the album's eleven, numbered on, without a heading.
  songs = bonus(2);
  context.buildTrackListHtml([...own, ...songs], { track_rows: songs.map((item) => (
    { path: item.path, section: '', release_set: true })) });
  assert.deepEqual(shown(), [['', [...main, '12 bonus 1|', '13 bonus 2|']]]);
  assert.deepEqual(songs.map((item) => item.track_number), [1, 2], 'tags unchanged');

  // The edition's order, not the files' numbers: files tagged 1, 2, 3, 4 that the edition lists 3, 1, 4, 2.
  const order = [2, 4, 1, 3];
  const joinedDisc = (number) => {
    songs = bonus(4);
    context.buildTrackListHtml([...own, ...songs], { track_rows: songs.map((item, index) => (
      { path: item.path, edition_disc: { number, title: 'Bonus Disc' }, joined_bonus: true, joined_position: order[index] })) });
  };
  // The album's untagged songs are "CD 1" only before a disc shown as CD 2.
  joinedDisc(3);
  assert.deepEqual(shown().map(([label]) => label), ['', 'CD 3 \u2022 Bonus Disc']);
  joinedDisc(1);
  assert.deepEqual(shown().map(([label]) => label), ['', 'CD 1 \u2022 Bonus Disc']);
  joinedDisc(2);
  assert.deepEqual(shown()[0], ['CD 1', main]);
  assert.ok(own.every((item) => !item.disc_number), 'tags unchanged');
  assert.deepEqual(shown()[1], ['CD 2 \u2022 Bonus Disc', ['1 bonus 3|', '2 bonus 1|', '3 bonus 4|', '4 bonus 2|']]);
  // Both discs named: the first by its songs' rows, never by the disc name tag of the joined disc's songs.
  const namedDiscs = (firstName) => {
    songs = bonus(4).map((item) => ({ ...item, disc_subtitle: 'Ash' }));
    context.buildTrackListHtml([...own, ...songs], { track_rows: [
      ...own.map((item) => ({ path: item.path, ...(firstName ? { release_disc: 1, disc_name: firstName } : {}) })),
      ...songs.map((item, index) => ({ path: item.path, edition_disc: { number: 2, title: 'Ash' }, joined_bonus: true,
        joined_position: index + 1 }))] });
    return shown().map(([label]) => label);
  };
  assert.deepEqual(namedDiscs('Ember'), ['CD 1 \u2022 Ember', 'CD 2 \u2022 Ash']);
  assert.deepEqual(namedDiscs(''), ['CD 1', 'CD 2 \u2022 Ash']);
  joinedDisc(2);
  // Its name does not turn the album's lengths into one per disc: main album, bonus disc, total.
  assert.equal(tableConfig.perDiscLengths, false);
  assert.ok(tableConfig.mainLength);
  assert.ok(tableConfig.bonusLength);
  songs = bonus(4);
  context.buildTrackListHtml([...own, ...songs], { track_rows: songs.map((item, index) => (
    { path: item.path, section: 'DELUXE EDITION BONUS TRACKS', release_set: true, joined_bonus: true, joined_position: order[index] })) });
  assert.deepEqual(shown()[0][1].slice(11).map((item) => item.split('|')[0]), ['12 bonus 3', '13 bonus 1', '14 bonus 4', '15 bonus 2']);
});

test('Album Details shows a set found on another edition as that disc, in disc order, without the edition', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (folder, number, disc) => ({ path: `C:/Music/${folder}/${number}.flac`, title: `${folder} ${number}`,
    track_number: number, disc_number: disc, duration_seconds: 180 });
  // One folder of the album's own songs, one of live songs that are disc 2 of another edition; none tagged a disc.
  const tracks = [track('own', 1), track('live', 1), track('own', 2), track('live', 2), track('odd', 1)];
  const live = (item) => ({ path: item.path, edition_disc: { number: 2, title: 'Live at the Harbour' } });
  context.buildTrackListHtml(tracks, { track_rows: [live(tracks[1]), live(tracks[3]),
    { path: tracks[4].path, section: 'LOCAL EXTRAS', local_extra: true }] });

  const shown = [...tableConfig.groups].map((group) => [group.discLabel, [...group.tracks].map((item) => item.title)]);
  assert.deepEqual(shown, [['', ['own 1', 'own 2']], ['CD 2 • Live at the Harbour', ['live 1', 'live 2', 'odd 1']]]);
  assert.equal(tableConfig.multiDisc, true);
  assert.equal(tableConfig.perDiscLengths, true, 'a named disc that no join brought keeps a length per disc');
});

test('Album Details names each CD of the matched release, the first included, and splits a flat folder by it', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (number, disc = null) => ({ path: `C:/Music/vela/${disc || 0}-${number}.flac`, title: `song ${number}`,
    track_number: number, disc_number: disc, duration_seconds: 180 });
  const named = (item, releaseDisc, name) => ({ path: item.path, release_disc: releaseDisc, disc_name: name });
  // One untagged folder: songs 1-3 are the release's CD "Verse", 4-5 its CD "Chorus".
  const flat = [1, 2, 3, 4, 5].map((number) => track(number));
  context.buildTrackListHtml(flat, { track_rows: flat.map((item, index) => (
    index < 3 ? named(item, 1, 'Verse') : named(item, 2, 'Chorus'))) });
  let shown = [...tableConfig.groups].map((group) => [group.discLabel, group.tracks.length]);
  assert.deepEqual(shown, [['CD 1 • Verse', 3], ['CD 2 • Chorus', 2]]);
  assert.equal(tableConfig.multiDisc, true);

  // Tagged CDs keep their own tracks and take the release's names.
  const tagged = [track(1, 1), track(2, 1), track(1, 2)];
  context.buildTrackListHtml(tagged, { track_rows: [named(tagged[0], 1, 'Verse'), named(tagged[1], 1, 'Verse'),
    named(tagged[2], 2, 'Chorus')] });
  shown = [...tableConfig.groups].map((group) => [group.discLabel, group.tracks.length]);
  assert.deepEqual(shown, [['CD 1 • Verse', 2], ['CD 2 • Chorus', 1]]);

  // A song set placed apart still closes the last CD under LOCAL EXTRAS.
  const extra = track(6);
  context.buildTrackListHtml([...flat, extra], { track_rows: [...flat.map((item, index) => (
    index < 3 ? named(item, 1, 'Verse') : named(item, 2, 'Chorus'))),
  { path: extra.path, section: 'LOCAL EXTRAS', local_extra: true }] });
  shown = [...tableConfig.groups].map((group) => [group.discLabel, group.tracks.length]);
  assert.deepEqual(shown, [['CD 1 • Verse', 3], ['CD 2 • Chorus', 3]]);

  // The negative: rows without CD names keep the plain table.
  context.buildTrackListHtml(flat, { track_rows: [] });
  assert.deepEqual([...tableConfig.groups].map((group) => group.discLabel), ['']);
});

test('Album Details lists each set of another release under its own heading, then LOCAL EXTRAS, after the album', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const track = (folder, number) => ({ path: `C:/Music/${folder}/${number}.flac`, title: `${folder} ${number}`,
    track_number: number, disc_number: 1, duration_seconds: 180 });
  // Between releases the first song's place decides: the single's song 1 comes before the EP's songs 2 and 3.
  const tracks = [track('own', 1), track('odd', 1), track('single', 1), track('own', 2), track('ep', 2),
    track('ep', 3)];
  const release = (item, section) => ({ path: item.path, section, release_set: true });
  context.buildTrackListHtml(tracks, { track_rows: [
    { path: tracks[1].path, section: 'LOCAL EXTRAS', local_extra: true },
    release(tracks[2], 'Breathe • Single'), release(tracks[4], 'Harbour Nights • EP'),
    release(tracks[5], 'Harbour Nights • EP')] });

  assert.deepEqual([...tableConfig.groups[0].tracks].map((item) => `${item.title}|${item.section}`), [
    'own 1|', 'own 2|', 'single 1|Breathe • Single', 'ep 2|Harbour Nights • EP', 'ep 3|Harbour Nights • EP',
    'odd 1|LOCAL EXTRAS']);
});

test('track modal hands a track row Latin form to the track table only beside the title it was made for', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
  });
  const tracks = [['夜明け', null], ['焦燥', 'A corrected title'], ['Kiss', null], ['Yuki', '雪', 'Yuki']].map(
    ([title, display, latin], index) => ({
      path: `music/${index}.flac`, title, display_title: display, track_number: index + 1, disc_number: 1,
      duration_seconds: 180, display_title_transliteration: latin, display_title_transliteration_language: latin && 'jpn',
    }));
  context.buildTrackListHtml(tracks, {
    track_rows: [
      { path: tracks[0].path, track_number: 1, title: '夜明け', title_transliteration: 'Yoake' },
      { path: tracks[1].path, track_number: 2, title: '焦燥', title_transliteration: 'Shousou' },
      { path: tracks[2].path, track_number: 3, title: 'Kiss' },
      { path: tracks[3].path, track_number: 4, title: 'Yuki' },
    ],
  });

  assert.deepEqual([...tableConfig.groups[0].tracks].map((track) => [track.title, track.titleTransliteration]),
    [['夜明け', 'Yoake'], ['A corrected title', ''], ['Kiss', ''], ['雪', 'Yuki']]);
  assert.equal(tableConfig.groups[0].tracks[3].titleTransliterationLanguage, 'jpn');
});

test('track modal leaves out the Latin form of an excluded language, of a tag title and of a corrected one', () => {
  let tableConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml: (config) => { tableConfig = config; return ''; },
    document: { documentElement: null },
    latinFormShown: (language) => language !== 'jpn',
  });
  const track = (index, title, corrected = {}) => ({
    path: `music/${index}.flac`, title, track_number: index, disc_number: 1, duration_seconds: 180, ...corrected });
  const row = (index, title, latin, language) => ({
    path: `music/${index}.flac`, track_number: index, title, title_transliteration: latin, title_transliteration_language: language });
  const corrected = (title, latin, language) => ({
    display_title: title, display_title_transliteration: latin, display_title_transliteration_language: language });
  context.buildTrackListHtml([
    track(1, '夜明け'), track(2, '새벽'),
    track(3, 'Yuki', corrected('雪', 'Yuki', 'jpn')), track(4, 'Nun', corrected('눈', 'Nun', 'kor')),
  ], { track_rows: [
    row(1, '夜明け', 'Yoake', 'jpn'), row(2, '새벽', 'Saebyeok', 'kor'), row(3, 'Yuki'), row(4, 'Nun'),
  ] });

  assert.deepEqual([...tableConfig.groups[0].tracks].map((item) => [item.title, item.titleTransliteration]),
    [['夜明け', ''], ['새벽', 'Saebyeok'], ['雪', ''], ['눈', 'Nun']]);
});

test('track modal playback refresh preserves generic Play track and Pause track accessible names', () => {
  const trackPath = 'C:\\Music\\Named Track.flac';
  const attributes = new Map([
    ['data-track-row-path', trackPath],
    ['data-track-title', 'Named Track'],
  ]);
  const button = {
    innerHTML: '',
    getAttribute(name) { return attributes.get(name) || ''; },
    setAttribute(name, value) { attributes.set(name, String(value)); },
  };
  const durationEl = {
    dataset: { originalDuration: '3:00' },
    textContent: '',
  };
  const row = {
    classList: { toggle() {} },
    getAttribute(name) { return attributes.get(name) || ''; },
    querySelector(selector) {
      if (selector === '.play-track-button') return button;
      if (selector === '[data-track-duration-path]') return durationEl;
      return null;
    },
  };
  const playback = { currentTime: 0, duration: 180, ended: false, paused: false };
  const context = loadHelper([], {
    state: { player: { current: { path: trackPath } } },
    document: {
      getElementById(id) { return id === 'track-modal' ? { hidden: false, querySelectorAll: () => [row] } : null; },
    },
    formatTrackDuration: () => '0:00',
    getPlayerPlaybackSnapshot: () => playback,
    escapeHtml: (value) => String(value ?? ''),
    syncAlbumTrackTablePlayback: loadAlbumTrackTableContext().syncAlbumTrackTablePlayback,
  });

  context.refreshTrackModalPlaybackState();
  assert.equal(attributes.get('aria-label'), 'Pause track');
  assert.match(button.innerHTML, /^<svg class="ui-icon album-track-table__play-icon ui-icon--pause"/);
  assert.doesNotMatch(button.innerHTML, /&#x23F8;|⏸/);
  assert.equal(durationEl.textContent, '0:00 / 0:00');
  assert.doesNotMatch(durationEl.textContent, /sep|8226|•/);

  let iconWrites = 0;
  let iconMarkup = button.innerHTML;
  Object.defineProperty(button, 'innerHTML', {
    get() { return iconMarkup; },
    set(value) { iconWrites += 1; iconMarkup = value; },
  });
  playback.currentTime = 1;
  context.refreshTrackModalPlaybackState();
  assert.equal(iconWrites, 0, 'time updates must preserve the icon targeted by an in-progress click');

  playback.paused = true;
  context.refreshTrackModalPlaybackState();
  assert.equal(iconWrites, 1, 'a playback state change updates the icon once');
  assert.equal(attributes.get('aria-label'), 'Play track');
  assert.match(button.innerHTML, /^<svg class="ui-icon album-track-table__play-icon ui-icon--play"/);
  assert.doesNotMatch(button.innerHTML, /&#x25B6;|▶/);
});

test('Loose Tracks playback refresh applies the AlbumTrackTable current and animation contract', () => {
  const trackPath = 'C:\\Music\\Loose Track.flac';
  const attributes = new Map([['data-track-row-path', trackPath]]);
  const classes = new Map();
  const buttonAttributes = new Map();
  const button = {
    innerHTML: '',
    getAttribute(name) { return buttonAttributes.get(name) || ''; },
    setAttribute(name, value) { buttonAttributes.set(name, String(value)); },
  };
  const durationEl = { dataset: { originalDuration: '3:00' }, textContent: '' };
  const row = {
    dataset: {},
    classList: { toggle(name, active) { classes.set(name, Boolean(active)); } },
    getAttribute(name) { return attributes.get(name) || ''; },
    querySelector(selector) {
      if (selector === '.play-track-button') return button;
      if (selector === '[data-track-duration-path]') return durationEl;
      return null;
    },
  };
  const rootAttributes = new Map();
  const context = loadHelper([], {
    state: { player: { current: { path: trackPath } } },
    document: {
      documentElement: { getAttribute(name) { return rootAttributes.get(name) || ''; } },
      getElementById(id) { return id === 'non-album-modal' ? { hidden: false, querySelectorAll: () => [row] } : null; },
    },
    formatTrackDuration(value) { return Number(value) === 42 ? '0:42' : '3:00'; },
    getPlayerPlaybackSnapshot: () => ({ currentTime: 42, duration: 180, ended: false, paused: false }),
    escapeHtml: (value) => String(value ?? ''),
    syncAlbumTrackTablePlayback: loadAlbumTrackTableContext().syncAlbumTrackTablePlayback,
  });

  context.refreshNonAlbumModalPlaybackState();
  assert.equal(classes.get('album-track-table__row--current'), true);
  assert.equal(classes.get('album-track-table__row--playing'), true);
  assert.equal(classes.get('album-track-table__row--animated'), true);
  assert.equal(row.dataset.trackPlaying, 'true');
  assert.equal(buttonAttributes.get('aria-label'), 'Pause track');
  assert.match(button.innerHTML, /^<svg class="ui-icon album-track-table__play-icon ui-icon--pause"/);
  assert.doesNotMatch(button.innerHTML, /&#x23F8;|⏸/);
  assert.equal(durationEl.textContent, '0:42 / 3:00');
  assert.doesNotMatch(durationEl.textContent, /sep|8226|•/);

  rootAttributes.set('data-album-playing-row-animation', 'disabled');
  context.refreshNonAlbumModalPlaybackState();
  assert.equal(classes.get('album-track-table__row--animated'), false);
});

// A playback position tick (about four a second) must not revisit every row of a long
// Loose Tracks page: at 1,000 rows each tick rewrote every duration cell, churning
// thousands of DOM nodes a second and starving the audio feed on phones.
function loadLooseTracksPage(rowCount) {
  const rows = [];
  const work = { rowsVisited: 0, durationWrites: 0, classWrites: 0 };
  for (let index = 0; index < rowCount; index += 1) {
    const rowPath = `C:\\Music\\Loose\\track-${index}.flac`;
    const classes = new Set(['album-track-table__row']);
    const attributes = new Map([['data-track-row-path', rowPath]]);
    const buttonAttributes = new Map([['aria-label', 'Play track']]);
    let durationText = '3:00';
    const durationEl = {
      dataset: { originalDuration: '3:00' },
      get textContent() { return durationText; },
      set textContent(value) { work.durationWrites += 1; durationText = String(value); },
      get innerHTML() { return durationText; },
      set innerHTML(value) { work.durationWrites += 1; durationText = String(value); },
    };
    const row = {
      dataset: {},
      classList: {
        contains: name => classes.has(name),
        toggle(name, active) {
          if (classes.has(name) !== Boolean(active)) work.classWrites += 1;
          if (active) classes.add(name); else classes.delete(name);
        },
      },
      getAttribute(name) {
        if (name === 'data-track-row-path') work.rowsVisited += 1;
        return attributes.get(name) || '';
      },
      querySelector(selector) {
        if (selector === '.play-track-button') {
          return {
            innerHTML: '',
            getAttribute: name => buttonAttributes.get(name) || '',
            setAttribute: (name, value) => buttonAttributes.set(name, String(value)),
          };
        }
        return selector === '[data-track-duration-path]' ? durationEl : null;
      },
      path: rowPath,
      durationEl,
    };
    rows.push(row);
  }
  const unescape = value => value.replace(/\\(.)/g, '$1');
  const page = {
    hidden: false,
    // The selectors AlbumTrackTable rows answer: their state classes and their path.
    querySelectorAll(selector) {
      return rows.filter(row => selector.split(',').some((part) => {
        const pathMatch = part.match(/\[data-track-row-path="((?:\\.|[^"\\])*)"\]/);
        if (pathMatch) return row.path === unescape(pathMatch[1]);
        const classMatch = part.match(/\.([\w-]+)\s*$/);
        return Boolean(classMatch) && row.classList.contains(classMatch[1]);
      }));
    },
  };
  const trackTable = loadAlbumTrackTableContext();
  const playback = { currentTime: 42, duration: 180, ended: false, paused: false };
  const context = loadHelper([], {
    state: { player: { current: { path: rows[0].path } } },
    document: {
      documentElement: { getAttribute: () => '' },
      getElementById: id => (id === 'non-album-modal' ? page : null),
      querySelectorAll: selector => (selector === '#non-album-modal [data-track-row-path]' ? rows : []),
    },
    formatTrackDuration: (value) => {
      const seconds = Math.floor(Number(value) || 0);
      return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    },
    getPlayerPlaybackSnapshot: () => playback,
    escapeHtml: value => String(value ?? ''),
    syncAlbumTrackTablePlayback: trackTable.syncAlbumTrackTablePlayback,
  });
  return { context, rows, work, playback };
}

function loadAlbumTrackTableContext() {
  const context = { escapeHtml: value => String(value ?? ''), encodeURIComponent, ButtonComponent };
  vm.createContext(context);
  for (const filename of ['compact-data-table.js', 'player-track-source.js', 'album-track-table.js']) {
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), filename), 'utf8'), context);
  }
  return context;
}

test('a Loose Tracks playback tick touches only the playing row, at 10 or 1,000 rows', () => {
  const perTick = {};
  for (const rowCount of [10, 1000]) {
    const { context, rows, work, playback } = loadLooseTracksPage(rowCount);
    context.refreshNonAlbumModalPlaybackState();
    assert.equal(rows[0].durationEl.textContent, '0:42 / 3:00');
    Object.assign(work, { rowsVisited: 0, durationWrites: 0, classWrites: 0 });
    playback.currentTime = 43;
    context.refreshNonAlbumModalPlaybackState();
    assert.equal(rows[0].durationEl.textContent, '0:43 / 3:00', 'the playing row shows the elapsed time');
    assert.equal(rows[1].durationEl.textContent, '3:00', 'other rows keep their own length');
    perTick[rowCount] = { ...work };

    // Moving to another track restores the previous row and marks only the new one.
    context.state.player.current = { path: rows[rowCount - 1].path };
    Object.assign(work, { rowsVisited: 0, durationWrites: 0, classWrites: 0 });
    context.refreshNonAlbumModalPlaybackState();
    assert.equal(rows[0].durationEl.textContent, '3:00');
    assert.equal(rows[0].classList.contains('album-track-table__row--playing'), false);
    assert.equal(rows[rowCount - 1].classList.contains('album-track-table__row--playing'), true);
    assert.ok(work.rowsVisited <= 2, `a track change visits ${work.rowsVisited} rows at ${rowCount}`);
  }
  assert.deepEqual(perTick[1000], perTick[10], 'per-tick work does not grow with the list');
  assert.ok(perTick[1000].rowsVisited <= 1, `a tick visits ${perTick[1000].rowsVisited} rows`);
  assert.ok(perTick[1000].durationWrites <= 1, `a tick rewrites ${perTick[1000].durationWrites} duration cells`);
  assert.equal(perTick[1000].classWrites, 0, 'an unchanged playing state writes no classes');
});

test('track modal cover transition hides pending image chrome over a blank placeholder', () => {
  const context = loadHelper([], {
    escapeHtml: (value) => String(value || ''),
  });
  const markup = context.buildTrackModalCoverVisualHtml({
    albumName: 'Kaipa',
    localCoverRef: '',
    remoteCoverUrl: 'https://images.example/kaipa.jpg',
  });

  assert.match(markup, /class="track-modal-cover-visual is-loading"/);
  assert.match(markup, /<span class="cover-placeholder" aria-hidden="true"><\/span>/);
  assert.match(markup, /data-cover-visual-state="pending"/);
  assert.match(markup, /aria-hidden="true"/);
  assert.doesNotMatch(markup, /Loading cover art/);
});

{
  const original = {
    key: 'original',
    name: 'Lightbulb Sun',
    album_artist: 'Porcupine Tree',
    year: 2000,
  };
  const specialEdition = {
    key: 'special-edition',
    name: 'Lightbulb Sun (Special Edition)',
    album_artist: 'Porcupine Tree',
    year: 2000,
    edition: 'Special Edition',
    release_date: '2000-11-21',
  };

  const context = loadHelper([original, specialEdition]);
  const releaseSet = context.getAlbumReleaseSet(specialEdition);
  const releaseKeys = Array.from(releaseSet.releases, (item) => item.key);
  const tabLabels = Array.from(releaseSet.releases, (item) => item.tabLabel);

  assert.deepEqual(
    releaseKeys,
    ['original', 'special-edition'],
  );
  assert.equal(releaseSet.selectedIndex, 1);
  assert.deepEqual(
    tabLabels,
    ['Original - 2000', 'Special Edition - 2000'],
  );
}

test('version tabs print edition names in release title case without changing the tags', () => {
  const original = { key: 'original', name: 'My Life in the Bush of Ghosts', album_artist: 'Brian Eno', year: 1981 };
  const remaster = {
    key: 'remaster',
    name: 'My Life in the Bush of Ghosts',
    album_artist: 'Brian Eno',
    year: 2006,
    edition: '2005 remaster',
  };
  const suffixed = {
    key: 'suffixed',
    name: 'My Life in the Bush of Ghosts (deluxe edition of the MTV iTunes cd)',
    album_artist: 'Brian Eno',
    year: 2010,
  };
  const context = loadHelper([original, remaster, suffixed]);
  const releaseSet = context.getAlbumReleaseSet(remaster);

  assert.deepEqual(
    Array.from(releaseSet.releases, (item) => item.tabLabel),
    ['Original - 1981', 'Deluxe Edition Of The MTV iTunes Cd - 2010', '2005 Remaster - 2006'],
  );
  assert.equal(remaster.edition, '2005 remaster');
});

test('openTagEditor titles its busy shell for the album it opens, never the one it showed last', () => {
  const tracks = [
    { path: 'C:\\Music\\ДДТ\\Студийные записи\\04. Студийная запись 4.mp3', disc_number: 1, track_number: 4 },
  ];
  const album = { key: 'ddt-studio-5', name: 'Студийные записи5', tracks };
  const subtitle = { textContent: 'Студийные записи - 13 files in editor - 1 selected' };
  const overlay = { hidden: true, setAttribute() {}, removeAttribute() {} };
  const scheduledFrames = [];
  const context = loadHelper([album], {
    bindOverlayPointerOrigin() {},
    document: { body: { classList: { add() {} } } },
    getTagEditorElements() {
      return { overlay, subtitle, applyButton: {} };
    },
    getTagEditorTracks() {
      return tracks;
    },
    renderTagEditor() {},
    scheduleBrowserAnimationFrame(callback) {
      scheduledFrames.push(callback);
    },
    showRepairAlert(message) {
      throw new Error(message);
    },
    tagEditorSubtitleText(subtitleAlbum, fileCount, selectedCount) {
      return `${subtitleAlbum.name} - ${fileCount} file(s) in editor - ${selectedCount} selected`;
    },
  });

  context.openTagEditor(album, { tracksMode: 'all' });

  // Owner (2026-12-11, "Approve"): the shell painted before the render already names this album.
  assert.equal(overlay.hidden, false);
  assert.equal(scheduledFrames.length, 1);
  assert.equal(subtitle.textContent, 'Студийные записи5 - 1 file(s) in editor - 1 selected');
});

test('openTagEditor orders a copied track list by disc, track number, and natural filename', () => {
  const originalTracks = [
    { key: 'disc-two', path: 'C:\\Music\\Artist\\Album\\01 - Disc Two.mp3', file_name: '01 - Disc Two.mp3', disc_number: 2, track_number: 1 },
    { key: 'filename-ten', path: 'C:\\Music\\Artist\\Album\\10 - Missing Number.mp3', file_name: '10 - Missing Number.mp3', disc_number: 1, track_number: null },
    { key: 'track-one-zulu', path: 'C:\\Music\\Artist\\Album\\01 - Zulu.mp3', file_name: '01 - Zulu.mp3', disc_number: 1, track_number: 1 },
    { key: 'filename-two', path: 'C:\\Music\\Artist\\Album\\2 - Missing Number.mp3', file_name: '2 - Missing Number.mp3', disc_number: 1, track_number: null },
    { key: 'missing-disc', path: 'C:\\Music\\Artist\\Album\\01 - Missing Disc.mp3', file_name: '01 - Missing Disc.mp3', disc_number: null, track_number: 1 },
    { key: 'track-one-alpha', path: 'C:\\Music\\Artist\\Album\\01 - Alpha.mp3', file_name: '01 - Alpha.mp3', disc_number: 1, track_number: 1 },
    { key: 'track-two', path: 'C:\\Music\\Artist\\Album\\02 - Track Two.mp3', file_name: '02 - Track Two.mp3', disc_number: 1, track_number: 2 },
    { key: 'path-lower', path: 'C:\\Music\\Artist\\Album\\03 - caf\u00e9.mp3', file_name: '03 - caf\u00e9.mp3', disc_number: 1, track_number: 3 },
    { key: 'path-upper', path: 'C:\\Music\\Artist\\Album\\03 - CAFE.mp3', file_name: '03 - CAFE.mp3', disc_number: 1, track_number: 3 },
    { key: 'key-lower', path: 'C:\\Music\\Artist\\Album\\04 - Same.mp3', file_name: '04 - Same.mp3', disc_number: 1, track_number: 4 },
    { key: 'KEY-LOWER', path: 'C:\\Music\\Artist\\Album\\04 - Same.mp3', file_name: '04 - Same.mp3', disc_number: 1, track_number: 4 },
  ];
  const originalSnapshot = structuredClone(originalTracks);
  const album = {
    key: 'artist-album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: originalTracks,
  };
  const overlay = { hidden: true };
  const applyButton = { disabled: false };
  const boundOverlays = [];
  let renderCount = 0;
  const scheduledFrames = [];
  const context = loadHelper([album], {
    bindOverlayPointerOrigin(candidate) {
      boundOverlays.push(candidate);
    },
    document: {
      body: {
        classList: {
          add() {},
        },
      },
    },
    getTagEditorElements() {
      return { overlay, applyButton };
    },
    getTagEditorTracks() {
      return originalTracks;
    },
    getTrackTagInitialValues(track) {
      return { title: String(track.key || '') };
    },
    renderTagEditor() {
      renderCount += 1;
    },
    scheduleBrowserAnimationFrame(callback) {
      scheduledFrames.push(callback);
      return scheduledFrames.length;
    },
    showRepairAlert(message) {
      throw new Error(message);
    },
  });

  context.openTagEditor(album, { tracksMode: 'all' });

  assert.equal(overlay.hidden, false);
  assert.equal(applyButton.disabled, true);
  assert.equal(renderCount, 0);
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();
  assert.equal(renderCount, 0);
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();

  assert.deepEqual(
    Array.from(context.state.tagEditor.tracks, (track) => track.key),
    [
      'track-one-alpha',
      'track-one-zulu',
      'track-two',
      'path-upper',
      'path-lower',
      'KEY-LOWER',
      'key-lower',
      'filename-two',
      'filename-ten',
      'disc-two',
      'missing-disc',
    ],
  );
  assert.equal(context.state.tagEditor.selectedPaths[0], originalTracks[5].path);
  assert.equal(context.state.tagEditor.anchorPath, originalTracks[5].path);
  assert.deepEqual(originalTracks, originalSnapshot);
  assert.deepEqual(boundOverlays, [overlay]);
  assert.equal(overlay.hidden, false);
  assert.equal(renderCount, 1);
});

test('opening a tag editor immediately supersedes an older album mutation claim through confirmation', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist-album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Selected' }],
  };
  const olderClaim = { id: 'older-save-task' };
  let activeClaim = olderClaim;
  const claimCalls = [];
  const settledClaims = [];
  const watchedTasks = [];
  let localViewMutationClaims = 0;
  const tagEditorOverlay = { hidden: true };
  const closedOverlay = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: {
        classList: {
          add() {},
          remove() {},
        },
      },
      getElementById() {
        return closedOverlay;
      },
    },
    getTagEditorElements() {
      return { overlay: tagEditorOverlay };
    },
    bindOverlayPointerOrigin() {},
    getTagEditConfirmElements() {
      return { overlay: closedOverlay };
    },
    getTagEditorTracks() {
      return album.tracks;
    },
    getTrackTagInitialValues(track) {
      return { title: track.title };
    },
    renderTagEditor() {},
    showRepairAlert() {},
    claimTagEditViewMutation(...args) {
      const claim = { id: `tag-editor-${claimCalls.length + 1}` };
      claimCalls.push({ args, claim });
      activeClaim = claim;
      return claim;
    },
    tagEditViewMutationStillOwnsResources(claim) {
      return claim === activeClaim;
    },
    settleTagEditViewMutation(claim) {
      settledClaims.push(claim);
    },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { title: 'Changed' } };
    },
    deepCloneJson(value) {
      return JSON.parse(JSON.stringify(value));
    },
    buildOptimisticUpdatedAlbumsFromEdits() {
      return [album];
    },
    applyUpdatedAlbumsToCurrentView() {
      return [album];
    },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    claimLocalViewStateNavigation() {
      localViewMutationClaims += 1;
    },
    watchSaveTask(taskId, options) {
      watchedTasks.push({ taskId, options });
    },
    async fetch() {
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            save_task_id: 'new-save-task',
            updated_albums: [],
          };
        },
      };
    },
  });

  context.openTagEditor(album, { tracksMode: 'all' });

  assert.equal(
    claimCalls.length,
    1,
    'opening the editor must claim the album before an older canonical response can apply',
  );
  const editorSessionClaim = claimCalls[0].claim;
  assert.equal(context.tagEditViewMutationStillOwnsResources(olderClaim), false);
  assert.equal(context.tagEditViewMutationStillOwnsResources(editorSessionClaim), true);

  context.closeTagEditor();

  assert.deepEqual(
    settledClaims,
    [editorSessionClaim],
    'closing the editor must settle its temporary mutation claim',
  );
  assert.equal(context.tagEditViewMutationStillOwnsResources(olderClaim), false);

  context.openTagEditor(album, { tracksMode: 'all' });
  const reopenedSessionClaim = claimCalls[1].claim;

  await context.confirmManualTagEdit();

  assert.equal(
    localViewMutationClaims,
    1,
    'confirmation must preempt an older canonical view response before publishing its optimistic edit',
  );
  assert.equal(watchedTasks.length, 1);
  const confirmedClaim = watchedTasks[0].options.tagEditMutationClaim;
  assert.ok(
    confirmedClaim === reopenedSessionClaim || confirmedClaim === activeClaim,
    'confirmation must reuse the editor claim or safely transition ownership to its successor',
  );
  assert.deepEqual(
    settledClaims,
    [editorSessionClaim, reopenedSessionClaim],
    'confirmation must settle the reopened temporary claim after creating the full edit claim',
  );
  assert.equal(context.tagEditViewMutationStillOwnsResources(olderClaim), false);
  assert.equal(context.tagEditViewMutationStillOwnsResources(confirmedClaim), true);
  assert.equal(
    watchedTasks[0].options.problematicMutationOriginKey,
    '',
    'an Album Details edit must record that Problematic Files did not originate the task',
  );
});

test('confirming a tag edit sends the save before drawing the optimistic Gallery', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist-album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Selected' }],
  };
  const events = [];
  const overlay = { hidden: true };
  const context = loadHelper([album], {
    document: { body: { classList: { add() {}, remove() {} } }, getElementById: () => overlay },
    getTagEditorElements: () => ({ overlay }),
    bindOverlayPointerOrigin() {},
    getTagEditConfirmElements: () => ({ overlay }),
    getTagEditorTracks: () => album.tracks,
    getTrackTagInitialValues: (track) => ({ title: track.title }),
    renderTagEditor() {},
    showRepairAlert(message) {
      events.push(`alert:${message}`);
    },
    claimTagEditViewMutation: () => ({ id: 'claim' }),
    tagEditViewMutationStillOwnsResources: () => true,
    settleTagEditViewMutation() {},
    buildChangedTagEditorUpdates: () => ({ [trackPath]: { album: 'Album Two' } }),
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    buildOptimisticUpdatedAlbumsFromEdits: () => [album],
    applyUpdatedAlbumsToCurrentView: () => [album],
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {
      events.push('render');
    },
    watchSaveTask() {},
    async fetch(url, init) {
      events.push(`fetch:${url}:${JSON.parse(init.body).updates[trackPath].album}`);
      return { ok: true, json: async () => ({ ok: true, updated_albums: [] }) };
    },
  });

  context.openTagEditor(album, { tracksMode: 'all' });
  await context.confirmManualTagEdit();

  assert.deepEqual(events.slice(0, 2), ['fetch:/utilities/edit-tags:Album Two', 'render']);
});

function ratingChoiceSave(choose) {
  const trackPath = 'C:\\Music\\Artist\\Album Two\\01 - Joining.flac';
  const album = {
    key: 'artist-album-two',
    name: 'Album Two',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album Two', title: 'Joining' }],
  };
  const sent = [];
  const alerts = [];
  const overlay = { hidden: true };
  const replies = [
    { ok: false, status: 409, json: async () => ({
      ok: false, error: 'rating_choice_required', ratings_ref: 'rc1.1.join', copies: [] }) },
    { ok: true, status: 200, json: async () => ({ ok: true, updated_albums: [] }) },
  ];
  const context = loadHelper([album], {
    document: { body: { classList: { add() {}, remove() {} } }, getElementById: () => overlay },
    getTagEditorElements: () => ({ overlay }),
    bindOverlayPointerOrigin() {},
    getTagEditConfirmElements: () => ({ overlay }),
    getTagEditorTracks: () => album.tracks,
    getTrackTagInitialValues: (track) => ({ title: track.title }),
    renderTagEditor() {},
    showRepairAlert(message, tone) {
      alerts.push(`${tone}:${message}`);
    },
    claimTagEditViewMutation: () => ({ id: 'claim' }),
    tagEditViewMutationStillOwnsResources: () => true,
    settleTagEditViewMutation() {},
    releaseFailedTagEditViewMutation() {},
    buildChangedTagEditorUpdates: () => ({ [trackPath]: { album: 'Album' } }),
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    buildOptimisticUpdatedAlbumsFromEdits: () => [album],
    applyUpdatedAlbumsToCurrentView: () => [album],
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    watchSaveTask() {},
    async fetch(_url, init) {
      sent.push(JSON.parse(init.body));
      return replies.shift();
    },
  });
  context.chooseRatingToKeep = choose;
  return { context, album, sent, alerts };
}

test('a save that joins albums rated differently asks once and is sent again with the rating chosen', async () => {
  const asked = [];
  const save = ratingChoiceSave(async (payload) => {
    asked.push(payload.ratings_ref);
    return { copy_ref: 'artist-album', ratings_ref: payload.ratings_ref };
  });

  save.context.openTagEditor(save.album, { tracksMode: 'all' });
  await save.context.confirmManualTagEdit();

  assert.deepEqual(asked, ['rc1.1.join']);
  assert.equal(save.sent.length, 2);
  assert.equal('rating_choice' in save.sent[0], false);
  assert.equal(JSON.stringify(save.sent[1].rating_choice),
    JSON.stringify([{ copy_ref: 'artist-album', ratings_ref: 'rc1.1.join' }]));
  assert.equal(save.sent[1].client_request_id, save.sent[0].client_request_id);
  assert.deepEqual(save.alerts.filter((alert) => alert.startsWith('error:')), []);
});

test('Cancel in the rating question saves nothing and says no error', async () => {
  const save = ratingChoiceSave(async () => null);

  save.context.openTagEditor(save.album, { tracksMode: 'all' });
  await save.context.confirmManualTagEdit();

  assert.equal(save.sent.length, 1);
  assert.deepEqual(save.alerts.filter((alert) => alert.startsWith('error:')), []);
});

test('closing the tag editor hides before deferred reorder cleanup', () => {
  const scheduledFrames = [];
  const scheduledIdle = [];
  const overlay = { hidden: false };
  const closedOverlay = { hidden: true };
  let rowCleanupCount = 0;
  let listReleaseCount = 0;
  const list = { replaceChildren() { listReleaseCount += 1; } };
  const context = loadHelper([], {
    document: {
      body: { classList: { remove() {} } },
      getElementById() { return closedOverlay; },
    },
    getTagEditorElements() { return { overlay, list }; },
    clearTagEditorReorderCue() { rowCleanupCount += 1; },
    requestAnimationFrame(callback) { scheduledFrames.push(callback); },
    requestIdleCallback(callback) { scheduledIdle.push(callback); },
  });

  context.closeTagEditor();

  assert.equal(overlay.hidden, true);
  assert.equal(rowCleanupCount, 0);
  assert.equal(listReleaseCount, 0);
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();
  assert.equal(rowCleanupCount, 0);
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();
  assert.equal(rowCleanupCount, 0);
  assert.equal(scheduledIdle.length, 1);
  scheduledIdle.shift()();
  assert.equal(rowCleanupCount, 1);
  assert.equal(listReleaseCount, 1);

  overlay.hidden = false;
  context.closeTagEditor();
  scheduledFrames.shift()();
  scheduledFrames.shift()();
  overlay.hidden = false;
  scheduledIdle.shift()();
  assert.equal(rowCleanupCount, 1, 'reopening must cancel stale cleanup');
  assert.equal(listReleaseCount, 1, 'reopening must retain the new editor rows');

  overlay.hidden = false;
  context.closeTagEditor();
  scheduledFrames.shift()();
  scheduledFrames.shift()();
  overlay.hidden = false;
  context.closeTagEditor();
  scheduledIdle.shift()();
  assert.equal(rowCleanupCount, 1, 'an older close must not clean a newer closed session');
  assert.equal(listReleaseCount, 1, 'an older close must not release newer session rows');
  scheduledFrames.shift()();
  scheduledFrames.shift()();
  scheduledIdle.shift()();
  assert.equal(rowCleanupCount, 2);
  assert.equal(listReleaseCount, 2);
});

test('Problematic Files tag edits own the detail overlay until the save is acknowledged, then apply its entry', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Selected' }],
  };
  const response = createDeferred();
  const claims = [];
  const settlements = [];
  const watchedTasks = [];
  const utilityModal = { hidden: false };
  const closedOverlay = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById(id) {
        if (id === 'utility-modal') return utilityModal;
        return closedOverlay;
      },
    },
    getTagEditConfirmElements() { return { overlay: closedOverlay }; },
    getTagEditorElements() { return { overlay: closedOverlay }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { track_number: '2' } };
    },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    claimProblematicSaveTaskMutation(taskId, originalAlbum, expectedAlbumKey) {
      const mutation = { taskId, albumKey: expectedAlbumKey };
      claims.push({ taskId, originalAlbum, expectedAlbumKey, mutation });
      return mutation;
    },
    settleProblematicSaveTaskMutation(taskId, options) {
      settlements.push({ taskId, options, watchesBefore: watchedTasks.length });
    },
    watchSaveTask(taskId, options) {
      watchedTasks.push({ taskId, options });
    },
    fetch() { return response.promise; },
  });
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    selectedProblematicKey: album.key,
    pendingProblematicSaveTasks: {},
  };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  const confirmation = context.confirmManualTagEdit();
  await Promise.resolve();

  assert.equal(claims.length, 1);
  assert.equal(claims[0].taskId, 'optimistic-tag-edit-1');
  assert.strictEqual(claims[0].originalAlbum, album);
  assert.equal(claims[0].expectedAlbumKey, album.key);

  response.resolve({
    ok: true,
    async json() {
      return {
        ok: true,
        save_task_id: 'persisted-save-task',
        save_task_status: 'completed',
        requires_view_refresh: true,
        updated_albums: [],
        updated_problematic_album: null,
      };
    },
  });
  await confirmation;

  assert.equal(claims[0].mutation.taskId, 'persisted-save-task');
  // The overlay ends with the acknowledgement, before the Gallery reconciliation, and the album with no
  // problem left leaves the list at the same moment.
  assert.equal(settlements.length, 1);
  assert.equal(settlements[0].taskId, 'persisted-save-task');
  assert.equal(settlements[0].watchesBefore, 0);
  assert.equal(settlements[0].options.reconcileSelection, true);
  assert.strictEqual(settlements[0].options.problematicAlbum, null);
  assert.equal(watchedTasks.length, 1);
  assert.equal(watchedTasks[0].taskId, 'persisted-save-task');
  assert.equal(watchedTasks[0].options.problematicMutationOriginKey, '');
  assert.equal(watchedTasks[0].options.problematicEntryApplied, true, 'no whole-list read follows the entry');
});

test('a finishing Problematic Files tag edit ends the detail overlay at the acknowledgement and keeps the list until the save completes', async () => {
  const trackPath = 'C:\Music\Artist\Album\01 - Selected.flac';
  const album = {
    key: 'artist::album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Selected', year: '' }],
  };
  const settlements = [];
  const watchedTasks = [];
  const closedOverlay = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById(id) {
        return id === 'utility-modal' ? { hidden: false } : closedOverlay;
      },
    },
    getTagEditConfirmElements() { return { overlay: closedOverlay }; },
    getTagEditorElements() { return { overlay: closedOverlay }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { year: '1999' } };
    },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    claimProblematicSaveTaskMutation(taskId, _originalAlbum, expectedAlbumKey) {
      return { taskId, albumKey: expectedAlbumKey };
    },
    settleProblematicSaveTaskMutation(taskId, options) {
      settlements.push({ taskId, options });
    },
    watchSaveTask(taskId, options) {
      watchedTasks.push({ taskId, options });
    },
    async fetch() {
      return {
        ok: true,
        status: 202,
        async json() {
          // As the server answers a save whose library update is still finishing.
          return {
            ok: true,
            save_task_id: 'finishing-save-task',
            save_task_status: 'finishing',
            requires_view_refresh: false,
            updated_albums: [],
            updated_problematic_album: null,
          };
        },
      };
    },
  });
  context.state.utility = {
    activeTab: 'problematic-files',
    loaded: true,
    selectedProblematicKey: album.key,
    pendingProblematicSaveTasks: {},
  };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(settlements.length, 1);
  assert.equal(settlements[0].taskId, 'finishing-save-task');
  assert.equal(settlements[0].options.reconcileSelection, true);
  assert.equal(
    Object.prototype.hasOwnProperty.call(settlements[0].options, 'problematicAlbum'),
    false,
    'an unfinished save has no entry yet: the album stays listed until the save completes',
  );
  assert.equal(watchedTasks.length, 1);
  assert.equal(watchedTasks[0].options.problematicMutationOriginKey, '');
  assert.equal(watchedTasks[0].options.problematicEntryApplied, false, 'the completed save reconciles the list');
});

test('Album Details falls back to natural filename order when track numbers are missing', () => {
  const context = loadHelper([]);
  const tracks = [
    {
      key: 'filename-ten',
      path: 'C:\\Music\\Artist\\Album\\10 - Tenth Signal.mp3', file_name: '10 - Tenth Signal.mp3',
      disc_number: 1,
      track_number: null,
    },
    {
      key: 'filename-two',
      path: 'C:\\Music\\Artist\\Album\\2 - Second Signal.mp3', file_name: '2 - Second Signal.mp3',
      disc_number: 1,
      track_number: null,
    },
  ];

  const grouped = context.groupAlbumTracks(tracks);

  assert.deepEqual(
    Array.from(grouped.groups[0].tracks, (track) => track.key),
    ['filename-two', 'filename-ten'],
  );
});

test('one CD with some tracks missing the disc tag shows as one track list in track order', () => {
  const context = loadHelper([], {
    state: { player: { current: null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
  });
  const tracks = [7, 8, 1, 2, 3, 4, 5, 6].map((number) => ({
    key: `track-${number}`,
    path: `C:\\Music\\Archspire\\The Vessel\\${number}.flac`,
    disc_number: number > 6 ? null : 1,
    disc_number_raw: number > 6 ? '' : '1',
    track_number: number,
  }));

  const grouped = context.groupAlbumTracks(tracks);

  assert.equal(grouped.groups.length, 1);
  assert.equal(grouped.multiDisc, false);
  assert.deepEqual(
    Array.from(grouped.groups[0].tracks, (track) => track.track_number),
    [1, 2, 3, 4, 5, 6, 7, 8],
  );
  const html = context.buildTrackListHtml(tracks);
  assert.doesNotMatch(html, /CD ?1/);
});

test('copies of an album in two folders are never pooled into one CD', () => {
  const context = loadHelper([]);
  // Tracks are named by opaque references; the server names each one's album folder (`folder_id`).
  const copy = (folder, disc) => [1, 2].map((number) => ({
    path: `${folder}TrackReference${number}`, folder_id: folder, disc_number: disc, disc_number_raw: disc ? String(disc) : '', track_number: number,
  }));
  const tracks = [
    ...copy('HolyWarOriginalFolder', 1),
    ...copy('HolyWarDeluxeDownload', null),
  ];

  const grouped = context.groupAlbumTracks(tracks);

  assert.equal(grouped.groups.length, 2);
  assert.deepEqual(Array.from(grouped.groups, (group) => group.tracks.length), [2, 2]);
});

test('Album Details ignores bonus-like album and path words when the raw disc label is ordinary', () => {
  const context = loadHelper([]);
  const grouped = context.groupAlbumTracks([
    {
      path: 'C:\\Music\\Rarity Outtakes Archive\\01 - Ordinary.mp3',
      album: 'Rarity Outtakes Archive',
      disc_number: 1,
      disc_number_raw: '1',
      track_number: 1,
      duration_seconds: 300,
    },
  ]);

  assert.deepEqual(
    Array.from(grouped.groups, (group) => group.isBonus),
    [false],
  );
});

test('Album Details keeps an inferred ordinary CD1 and numeric CD2 out of bonus groups', () => {
  const context = loadHelper([]);
  const grouped = context.groupAlbumTracks([
    {
      path: 'C:\\Music\\Artist\\Album\\01 - First.mp3',
      disc_number: null,
      disc_number_raw: '',
      track_number: 1,
    },
    {
      path: 'C:\\Music\\Artist\\Album\\02 - Second.mp3',
      disc_number: 2,
      disc_number_raw: '2',
      track_number: 2,
    },
  ]);

  assert.deepEqual(
    Array.from(grouped.groups, (group) => ({
      discLabel: group.discLabel,
      isBonus: group.isBonus,
    })),
    [
      { discLabel: 'CD1', isBonus: false },
      { discLabel: 'CD2', isBonus: false },
    ],
  );
});

test('Album Details labels a numeric bonus medium from its separate disc title', () => {
  let renderedConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: '' } },
    document: { documentElement: { getAttribute: () => null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '',
    formatLoopTime: () => '',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(config) {
      renderedConfig = config;
      return '<div>table</div>';
    },
  });
  const tracks = [
    {
      path: 'C:\\Music\\Artist\\Album\\CD2\\01 - Bonus.mp3',
      title: 'Bonus Track',
      disc_number: 2,
      disc_number_raw: '2/2',
      total_discs: 2,
      disc_subtitle: 'Bonus',
      track_number: 1,
    },
  ];
  const grouped = context.groupAlbumTracks(tracks);

  assert.deepEqual(
    Array.from(grouped.groups, (group) => ({
      discLabel: group.discLabel,
      discSubtitle: group.discSubtitle,
      isBonus: group.isBonus,
    })),
    [{ discLabel: 'CD2', discSubtitle: 'Bonus', isBonus: true }],
  );
  context.buildTrackListHtml(tracks);
  assert.equal(renderedConfig.groups[0].discLabel, 'CD 2 • Bonus');
  assert.equal(renderedConfig.groups[0].namedSection, undefined, 'a disc subtitle is a CD name, not a named section');
});

test('Album Details treats an explicit raw bonus-disc label as bonus evidence', () => {
  const context = loadHelper([]);
  const grouped = context.groupAlbumTracks([
    {
      path: 'C:\\Music\\Artist\\Album\\01 - Bonus.mp3',
      disc_number: 2,
      disc_number_raw: 'Bonus Disc',
      track_number: 1,
      duration_seconds: 270,
    },
  ]);

  assert.deepEqual(
    Array.from(grouped.groups, (group) => ({
      discLabel: group.discLabel,
      isBonus: group.isBonus,
      durationSeconds: group.tracks.reduce(
        (sum, track) => sum + track.duration_seconds,
        0,
      ),
    })),
    [{ discLabel: 'Bonus Disc', isBonus: true, durationSeconds: 270 }],
  );
});

test('Album Details separates exact main and bonus durations for mixed explicit disc labels', () => {
  const context = loadHelper([]);
  const grouped = context.groupAlbumTracks([
    {
      path: 'C:\\Music\\Artist\\Album\\01 - Main.mp3',
      disc_number: 1,
      disc_number_raw: '1',
      track_number: 1,
      duration_seconds: 180,
    },
    {
      path: 'C:\\Music\\Artist\\Album\\02 - Bonus.mp3',
      disc_number: 2,
      disc_number_raw: 'Bonus Disc',
      track_number: 1,
      duration_seconds: 245,
    },
  ]);

  assert.deepEqual(
    Array.from(grouped.groups, (group) => ({
      isBonus: group.isBonus,
      durationSeconds: group.tracks.reduce(
        (sum, track) => sum + track.duration_seconds,
        0,
      ),
    })),
    [
      { isBonus: false, durationSeconds: 180 },
      { isBonus: true, durationSeconds: 245 },
    ],
  );
});

test('Album Details highlights matching track credits without highlighting unrelated compilation tracks', () => {
  let renderedConfig;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: 'the court' } },
    document: { documentElement: { getAttribute: () => null } },
    escapeHtml: value => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    formatLoopTime: () => '0:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(config) { renderedConfig = config; return '<div>table</div>'; },
  });
  const tracks = [
    { path: 'court.flac', title: 'Anastasius Epitaph', artist: 'The Court', track_number: 1 },
    { path: 'other.flac', title: 'The Crossing', artist: 'Willowglass', track_number: 2 },
    { path: 'title.flac', title: 'The Court of Dreams', artist: 'Another Artist', track_number: 3 },
  ];
  context.buildTrackListHtml(tracks, {
    album_artist: 'Various Artists',
    track_rows: tracks.map(track => ({ path: track.path, title: track.title, secondary_artist: track.artist })),
  });
  assert.deepEqual(Array.from(renderedConfig.groups.flatMap(group => group.tracks), track => track.isSearchMatch),
    [true, false, true]);
});

// TRACK-ARTIST-FEATURED (owner, 11-29, Dark Moor2): a track without the server's row (an edited credit not yet read
// back) shows its own artist under its title when that artist is not the album's; the album's own tracks show none.
test('Album Details credits a track artist that is not the album artist when the server row is missing', () => {
  let renderedConfig;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: '' } },
    document: { documentElement: { getAttribute: () => null } },
    escapeHtml: value => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    formatLoopTime: () => '0:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(config) { renderedConfig = config; return '<div>table</div>'; },
  });
  context.buildTrackListHtml([
    { path: 'one.mp3', title: 'Shadowland', artist: 'Dark Moor', album_artist: 'Dark Moor', track_number: 1 },
    { path: 'two.mp3', title: 'Hand of Doom', artist: 'Dark Moor2', album_artist: 'Dark Moor', track_number: 2 },
    { path: 'three.mp3', title: 'Calling', artist: 'Guest', album_artist: 'Dark Moor', track_number: 3 },
  ], {
    album_artist: 'Dark Moor',
    track_rows: [{ path: 'three.mp3', title: 'Calling', secondary_artist: 'Server Credit' }],
  });
  assert.deepEqual(Array.from(renderedConfig.groups.flatMap(group => group.tracks), track => track.secondaryArtist),
    ['', 'Dark Moor2', 'Server Credit']);
});

test('Album Details highlights every track on a disc whose CD name matches the search', () => {
  let renderedConfig;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: 'v-rox festival' } },
    document: { documentElement: { getAttribute: () => null } },
    escapeHtml: value => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    formatLoopTime: () => '0:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(config) { renderedConfig = config; return '<div>table</div>'; },
  });
  context.buildTrackListHtml([
    { path: 'cd1-1.mp3', title: 'Opener', disc_number: 1, total_discs: 2, disc_subtitle: 'Moscow 2014', track_number: 1 },
    { path: 'cd2-1.mp3', title: 'Encore', disc_number: 2, total_discs: 2, disc_subtitle: 'V-ROX Festival 2015', track_number: 1 },
    { path: 'cd2-2.mp3', title: 'Finale', disc_number: 2, total_discs: 2, disc_subtitle: 'V-ROX Festival 2015', track_number: 2 },
  ], { album_artist: 'Owner' });

  assert.deepEqual(
    Array.from(renderedConfig.groups, group => [group.discLabel, Array.from(group.tracks, track => track.isSearchMatch)]),
    [['CD 1 • Moscow 2014', [false]], ['CD 2 • V-ROX Festival 2015', [true, true]]],
  );
});

test('Album Details passes main and bonus group semantics into AlbumTrackTable', () => {
  let renderedConfig = null;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: '' } },
    document: { documentElement: { getAttribute: () => null } },
    escapeHtml: (value) => String(value ?? ''),
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    formatLoopTime: () => '0:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(config) {
      renderedConfig = config;
      return '<div>table</div>';
    },
  });

  context.buildTrackListHtml([
    { path: 'main.flac', title: 'Main', disc_number: 1, disc_number_raw: '1', track_number: 1 },
    { path: 'bonus.flac', title: 'Bonus', disc_number: 2, disc_number_raw: 'Bonus Disc', track_number: 1 },
  ]);

  assert.deepEqual(
    Array.from(renderedConfig.groups, (group) => ({ discLabel: group.discLabel, isBonus: group.isBonus })),
    [
      { discLabel: 'CD 1', isBonus: false },
      { discLabel: 'Bonus Disc', isBonus: true },
    ],
  );
});

for (const scenario of [
  { name: 'explicit bonus', discs: [['1', 180], ['Bonus Disc', 1350]], expected: ['180', '1350'] },
  { name: 'multiple main and bonus discs', discs: [['1', 100], ['2', 80], ['Bonus Disc', 1000], ['Extras', 350]], expected: ['180', '1350'] },
  { name: 'ordinary numbered discs', discs: [['1', 180], ['2', 1350]], expected: ['', ''] },
  { name: 'single bonus-labeled group', discs: [['Bonus Disc', 1350]], expected: ['', ''] },
  { name: 'multiple bonus-only groups', discs: [['Bonus Disc', 1000], ['Extras', 350]], expected: ['', ''] },
]) {
  test(`Album Details supplies classified duration summaries for ${scenario.name}`, () => {
    let renderedConfig;
    const context = loadHelper([], {
      state: { player: { current: null }, view: { query: '' } },
      document: { documentElement: { getAttribute: () => null } },
      getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
      formatTrackDuration: (seconds) => seconds > 0 ? String(seconds) : '',
      buildAlbumTrackTableHtml(config) { renderedConfig = config; return '<div>table</div>'; },
    });
    context.buildTrackListHtml(scenario.discs.map(([label, seconds], index) => ({
      path: `Bonus title/Extras folder/track-${index}.flac`, title: 'Bonus title',
      disc_number: index + 1, disc_number_raw: label, track_number: 1, duration_seconds: seconds,
    })), null, '25m 30s');
    assert.deepEqual([renderedConfig.mainLength, renderedConfig.bonusLength], scenario.expected);
    assert.equal(renderedConfig.totalLength, '25m 30s');
  });
}

test('Album Details displays the tagged track number, then filename number, else no number (owner, 11-17)', () => {
  const context = loadHelper([]);
  const getDisplayNumber = context.getAlbumTrackDisplayNumber;

  assert.deepEqual(
    [
      getDisplayNumber?.({
        path: 'C:\\Music\\Artist\\Album\\03 - Tagged As Seven.mp3', file_name: '03 - Tagged As Seven.mp3',
        track_number: 7,
      }, 0),
      getDisplayNumber?.({
        path: 'C:\\Music\\Artist\\Album\\03. Missing Track Tag.mp3', file_name: '03. Missing Track Tag.mp3',
        track_number: null,
      }, 1),
      getDisplayNumber?.({
        path: 'C:\\Music\\Artist\\Album\\Untitled.mp3', file_name: 'Untitled.mp3',
        track_number: null,
      }, 8),
    ],
    // A track with neither shows no number: a row position duplicated real numbers after a split (BUGFIX-16).
    [7, 3, ''],
  );
});

test('auto-number restarts the configured sequence for each disc in a consecutive range', () => {
  const context = loadHelper([]);
  assert.equal(
    typeof context.buildSelectedTrackNumberValues,
    'function',
    'the runtime must expose the approved pure configurable auto-number helper',
  );
  const tracks = [
    { path: 'D:\\Album\\Disc 1\\01 Existing.flac', disc_number: 1, track_number: 8 },
    { path: 'D:\\Album\\Disc 1\\02 Selected.flac', disc_number: 1, track_number: null },
    { path: 'D:\\Album\\Disc 1\\03 Selected.flac', disc_number: 1, track_number: null },
    { path: 'D:\\Album\\Disc 2\\01 Selected.flac', disc_number: 2, track_number: 12 },
    { path: 'D:\\Album\\Disc 2\\02 Selected.flac', disc_number: 2, track_number: null },
    { path: 'D:\\Album\\Disc 2\\03 Existing.flac', disc_number: 2, track_number: null },
  ];
  const selectedPaths = [tracks[4].path, tracks[1].path, tracks[2].path, tracks[3].path];
  const values = context.buildSelectedTrackNumberValues(tracks, selectedPaths, 7);

  assert.deepEqual(
    JSON.parse(JSON.stringify(values)),
    {
      [tracks[1].path]: '7',
      [tracks[2].path]: '8',
      [tracks[3].path]: '7',
      [tracks[4].path]: '8',
    },
  );
  assert.equal(values[tracks[0].path], undefined);
  assert.equal(values[tracks[5].path], undefined);
});

test('auto-number rejects zero, one, gapped, and invalid-start selections', () => {
  const context = loadHelper([]);
  assert.equal(
    typeof context.buildSelectedTrackNumberValues,
    'function',
    'the runtime must expose the approved pure configurable auto-number helper',
  );
  const tracks = [
    { path: 'D:\\Album\\01 Only.flac', disc_number: 1, track_number: 7 },
    { path: 'D:\\Album\\02 Other.flac', disc_number: 1, track_number: 9 },
    { path: 'D:\\Album\\03 Last.flac', disc_number: 1, track_number: 11 },
  ];
  const build = (selectedPaths, startAt) => JSON.parse(JSON.stringify(
    context.buildSelectedTrackNumberValues(tracks, selectedPaths, startAt),
  ));

  assert.deepEqual(build([], 3), {});
  assert.deepEqual(build([tracks[0].path], 3), {});
  assert.deepEqual(build([tracks[0].path, tracks[2].path], 3), {});
  for (const invalidStart of ['', 0, -1, 1.5, 'two', null, undefined]) {
    assert.deepEqual(
      build([tracks[0].path, tracks[1].path], invalidStart),
      {},
      `start ${String(invalidStart)} must be rejected`,
    );
  }
});

test('auto-number uses deterministic file order instead of selected-path order', () => {
  const context = loadHelper([]);
  const tracks = [
    { path: 'D:\\Album\\10 Later.flac', file_name: '10 Later.flac', disc_number: 1, track_number: null },
    { path: 'D:\\Album\\2 Earlier.flac', file_name: '2 Earlier.flac', disc_number: 1, track_number: null },
  ];

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.buildSelectedTrackNumberValues(
      tracks,
      [tracks[0].path, tracks[1].path],
      4,
    ))),
    {
      [tracks[1].path]: '4',
      [tracks[0].path]: '5',
    },
  );
  assert.equal(
    context.deriveTagEditorAutoNumberStart(
      [
        { path: 'D:\\Album\\02 Filename Evidence.flac', file_name: '02 Filename Evidence.flac', disc_number: 1, track_number: null },
        { path: 'D:\\Album\\03 Next.flac', file_name: '03 Next.flac', disc_number: 1, track_number: null },
        { path: 'D:\\Album\\10 Later.flac', file_name: '10 Later.flac', disc_number: 1, track_number: null },
      ],
      ['D:\\Album\\02 Filename Evidence.flac', 'D:\\Album\\03 Next.flac'],
    ),
    '2',
    'a consecutive 02/03 selection derives its start from the leading filename number',
  );
  assert.equal(
    context.deriveTagEditorAutoNumberStart(
      [
        { path: 'D:\\Album\\01 First.flac', disc_number: 1, track_number: null },
        { path: 'D:\\Album\\02 Second.flac', disc_number: 1, track_number: null },
        { path: 'D:\\Album\\03 Third.flac', disc_number: 1, track_number: null },
        { path: 'D:\\Album\\Alpha.flac', disc_number: 1, track_number: null },
        { path: 'D:\\Album\\Beta.flac', disc_number: 1, track_number: null },
      ],
      ['D:\\Album\\Alpha.flac', 'D:\\Album\\Beta.flac'],
    ),
    '4',
    'a no-leading selection derives the first selected track\'s 1-based ordered index',
  );
  assert.equal(
    context.deriveTagEditorAutoNumberStart(
      [
        { path: 'D:\\Album\\Alpha.flac', disc_number: 1, track_number: null },
        { path: 'D:\\Album\\Beta.flac', disc_number: 1, track_number: null },
      ],
      ['D:\\Album\\Alpha.flac', 'D:\\Album\\Beta.flac'],
    ),
    '1',
    'a first-row no-leading selection falls back to its 1-based ordered index',
  );
});

test('auto-number remains staged during track inspection and restores from its original range', () => {
  const firstPath = 'D:\\Album\\01 First.flac';
  const secondPath = 'D:\\Album\\02 Second.flac';
  const tracks = [
    { path: firstPath, disc_number: 1, track_number: 11 },
    { path: secondPath, disc_number: 2, track_number: 12 },
  ];
  let renderCount = 0;
  let selectedPaths = [firstPath, secondPath];
  const controls = { hidden: true };
  const startInput = { value: '4' };
  const buttonAttributes = new Map();
  const button = {
    disabled: true,
    setAttribute(name, value) { buttonAttributes.set(name, value); },
  };
  const elements = {
    'tag-editor-auto-number-controls': controls,
    'tag-editor-auto-number-start': startInput,
    'tag-editor-auto-number': button,
  };
  const context = loadHelper([], {
    document: {
      getElementById(id) { return elements[id] || null; },
    },
    getSelectedTagEditorPaths() { return selectedPaths; },
    getTagEditorElements() {
      return { autoNumberStart: startInput };
    },
    renderTagEditor() { renderCount += 1; },
  });
  context.state.tagEditor = {
    tracks,
    values: {
      [firstPath]: {
        disc_number: '1', genre: 'Rock', title: 'First', track_number: '11',
      },
      [secondPath]: {
        disc_number: '2', genre: 'Metal', title: 'Second', track_number: '12',
      },
    },
    autoNumberStartValue: '4',
    autoNumberSelectionSignature: '',
    autoNumberActive: false,
    autoNumberAppliedSelectionSignature: '',
    autoNumberTrackNumberSnapshots: {},
  };

  context.syncTagEditorAutoNumberControls();
  startInput.value = '4';
  context.state.tagEditor.autoNumberStartValue = '4';
  context.autoNumberSelectedTagEditorTracks();

  assert.deepEqual(JSON.parse(JSON.stringify(context.state.tagEditor.values)), {
    [firstPath]: { disc_number: '1', genre: 'Rock', title: 'First', track_number: '4' },
    [secondPath]: { disc_number: '2', genre: 'Metal', title: 'Second', track_number: '4' },
  });
  assert.equal(context.state.tagEditor.autoNumberActive, true);
  assert.equal(buttonAttributes.get('aria-pressed'), 'true');

  selectedPaths = [firstPath];
  context.syncTagEditorAutoNumberControls();

  assert.deepEqual(JSON.parse(JSON.stringify(context.state.tagEditor.values)), {
    [firstPath]: { disc_number: '1', genre: 'Rock', title: 'First', track_number: '4' },
    [secondPath]: { disc_number: '2', genre: 'Metal', title: 'Second', track_number: '4' },
  });
  assert.equal(buttonAttributes.get('aria-pressed'), 'false');

  selectedPaths = [firstPath, secondPath];
  context.syncTagEditorAutoNumberControls();
  assert.equal(buttonAttributes.get('aria-pressed'), 'true');

  context.autoNumberSelectedTagEditorTracks();

  assert.deepEqual(JSON.parse(JSON.stringify(context.state.tagEditor.values)), {
    [firstPath]: { disc_number: '1', genre: 'Rock', title: 'First', track_number: '11' },
    [secondPath]: { disc_number: '2', genre: 'Metal', title: 'Second', track_number: '12' },
  });
  assert.equal(context.state.tagEditor.autoNumberActive, false);
  assert.equal(renderCount, 2);
});

test('auto-number preserves a valid user-entered start across an unrelated sync', () => {
  const firstPath = 'D:\\Album\\01 First.flac';
  const secondPath = 'D:\\Album\\02 Second.flac';
  const controls = { hidden: true };
  const startInput = { value: '' };
  const buttonAttributes = new Map();
  const button = {
    disabled: true,
    setAttribute(name, value) { buttonAttributes.set(name, value); },
  };
  const elements = {
    'tag-editor-auto-number-controls': controls,
    'tag-editor-auto-number-start': startInput,
    'tag-editor-auto-number': button,
  };
  const tracks = [
    { path: firstPath, disc_number: 1, track_number: 1 },
    { path: secondPath, disc_number: 1, track_number: 2 },
  ];
  const context = loadHelper([], {
    document: {
      getElementById(id) { return elements[id] || null; },
    },
    getSelectedTagEditorPaths() { return [firstPath, secondPath]; },
  });
  context.state.tagEditor = {
    tracks,
    autoNumberSelectionSignature: '',
    autoNumberStartValue: '',
  };

  context.syncTagEditorAutoNumberControls();
  assert.equal(startInput.value, '1');

  startInput.value = '7';
  context.state.tagEditor.autoNumberStartValue = '7';
  context.syncTagEditorAutoNumberControls();

  assert.equal(controls.hidden, false);
  assert.equal(button.disabled, false);
  assert.equal(buttonAttributes.get('aria-pressed'), 'false');
  assert.equal(startInput.value, '7');
  assert.equal(context.state.tagEditor.autoNumberStartValue, '7');
});

test('assigning Non-album rarity applies after the warning modal confirmation', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Album Track.flac';
  const album = {
    key: 'artist-album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', exception_type: '' }],
  };
  const modal = { hidden: false };
  const tagEditorModal = { hidden: false };
  const closedModal = { hidden: true };
  const alerts = [];
  const fetchCalls = [];
  const bodyClasses = new Set(['modal-open']);
  const context = loadHelper([album], {
    document: {
      body: {
        classList: {
          add(value) { bodyClasses.add(value); },
          remove(value) { bodyClasses.delete(value); },
        },
      },
      getElementById(id) {
        if (id === 'tag-edit-confirm-modal') return modal;
        if (id === 'tag-editor-modal') return tagEditorModal;
        return closedModal;
      },
    },
    getTagEditConfirmElements() { return { overlay: modal }; },
    getTagEditorElements() { return { overlay: tagEditorModal }; },
    buildChangedTagEditorUpdates() {
      return {
        [trackPath]: {
          exception_type: 'Non-album rarity',
        },
      };
    },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    applyUpdatedAlbumsToCurrentView() {},
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    applyViewPayload() {},
    renderTrackModalRelease() {},
    watchSaveTask() {},
    escapeHtml(value) { return String(value); },
    showRepairAlert(message, kind) { alerts.push({ message: String(message), kind }); },
    async fetch(url, options) {
      fetchCalls.push({ url, options });
      return { ok: true, async json() { return { ok: true, updated_albums: [] }; } };
    },
  });
  context.state.tagEditor = {
    album,
    tracks: album.tracks,
    values: { [trackPath]: { album: 'Album', exception_type: 'Non-album rarity' } },
  };

  await context.confirmManualTagEdit();

  assert.equal(fetchCalls.length, 1, 'accepting the warning modal must perform the mutation');
  assert.equal(modal.hidden, true, 'the accepted warning modal must close');
  assert.equal(
    alerts.some(({ message }) => /non-album rarity/i.test(message) && /album tag/i.test(message)),
    false,
    'the centered confirmation modal owns the warning instead of the global repair alert',
  );
});

test('Non-album rarity warning uses the effective pending album tag', () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Album Track.flac';
  const album = {
    key: 'artist-album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', exception_type: '' }],
  };
  const context = loadHelper([album]);
  context.state.tagEditor = {
    album,
    tracks: album.tracks,
    values: {},
  };

  assert.equal(
    context.nonAlbumRarityWarningFingerprint(album, {
      [trackPath]: {
        album: '',
        exception_type: 'Non-album rarity',
      },
    }),
    '',
    'clearing the album in the same edit must not warn',
  );

  album.tracks[0].album = '';
  assert.notEqual(
    context.nonAlbumRarityWarningFingerprint(album, {
      [trackPath]: {
        album: 'New Album',
        exception_type: 'Non-album rarity',
      },
    }),
    '',
    'adding an album in the same edit must warn',
  );
});

test('queued tag edit with empty response albums retains the nonempty optimistic albums', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [{ path: trackPath, album: 'Album', album_artist: 'Artist', year: 2001 }],
  };
  const optimisticAlbums = [
    {
      key: 'artist::renamed::2000',
      name: 'Renamed',
      album_artist: 'Artist',
      year: 2000,
      tracks: [{ ...album.tracks[0], album: 'Renamed' }],
    },
  ];
  const applyCalls = [];
  const renderCalls = [];
  const watchedTasks = [];
  const scheduledFrames = [];
  const scheduledTimers = [];
  const mutationClaim = { id: 'tag-edit-claim-1' };
  const claimCalls = [];
  const optimisticSplitCalls = [];
  const optimisticSplit = { taskIds: ['cover-task-1'] };
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: {
        classList: {
          add() {},
          remove() {},
        },
      },
      getElementById() {
        return closedModal;
      },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: 'Renamed' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() {
      return optimisticAlbums;
    },
    deepCloneJson(value) {
      return JSON.parse(JSON.stringify(value));
    },
    applyUpdatedAlbumsToCurrentView(albums, options) {
      applyCalls.push({ albums, options });
    },
    recordCoverLookupOptimisticSplit(...args) {
      optimisticSplitCalls.push(args);
      return optimisticSplit;
    },
    updateOpenTrackModalAfterTagEdit() {},
    renderView(options) {
      renderCalls.push(options);
    },
    showRepairAlert() {},
    claimTagEditViewMutation(...args) {
      claimCalls.push(args);
      return mutationClaim;
    },
    scheduleBrowserAnimationFrame(callback) {
      scheduledFrames.push(callback);
      return scheduledFrames.length;
    },
    scheduleBrowserTimeout(callback, delay) {
      scheduledTimers.push({ callback, delay });
      return scheduledTimers.length;
    },
    watchSaveTask(taskId, options) {
      watchedTasks.push({ taskId, options });
    },
    async fetch() {
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            save_task_id: 'save-task-1',
            updated_albums: [],
          };
        },
      };
    },
  });
  context.state.tagEditor = {
    album,
    tracks: album.tracks,
    values: {},
  };

  await context.confirmManualTagEdit();

  assert.equal(
    applyCalls.length,
    1,
    'an empty queued response must retain the already-rendered optimistic state without another apply',
  );
  assert.strictEqual(applyCalls[0].albums, optimisticAlbums);
  assert.deepEqual(optimisticSplitCalls, [[album, optimisticAlbums]]);
  assert.equal(
    renderCalls.length,
    1,
    'an empty queued response must not rerender the already-visible optimistic gallery',
  );
  assert.equal(watchedTasks.length, 0, 'save-task polling must not start in the edit-response turn');
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();
  assert.equal(watchedTasks.length, 0);
  assert.equal(scheduledFrames.length, 1);
  scheduledFrames.shift()();
  assert.equal(watchedTasks.length, 0);
  assert.equal(scheduledTimers.length, 1);
  assert.equal(scheduledTimers[0].delay, 300);
  scheduledTimers.shift().callback();
  assert.equal(watchedTasks.length, 1);
  assert.equal(watchedTasks[0].taskId, 'save-task-1');
  assert.strictEqual(watchedTasks[0].options.originalAlbum, album);
  assert.strictEqual(
    watchedTasks[0].options.tagEditMutationClaim,
    mutationClaim,
    'the queued save-task watcher must receive the optimistic mutation ownership claim',
  );
  assert.strictEqual(watchedTasks[0].options.coverLookupOptimisticSplit, optimisticSplit);
  assert.strictEqual(claimCalls[0][0], album);
  assert.deepEqual(Array.from(claimCalls[0][1]), [trackPath]);
  assert.deepEqual(
    JSON.parse(JSON.stringify(claimCalls[0][2])),
    { [trackPath]: { album: 'Renamed' } },
  );
  assert.equal(
    watchedTasks[0].options.preserveAbsoluteScroll,
    true,
    'manual tag edits must scope absolute-scroll preservation to their save-task finalization',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(renderCalls[0])),
    {
      preserveScroll: true,
      preserveAbsoluteScroll: true,
      preserveMountedGalleryChildren: true,
    },
    'an identity-changing optimistic edit must preserve coordinates and patch mounted cards by identity',
  );
});

test('terminal tag edit refresh skips stale response fragments before canonical reconciliation', async () => {
  const trackPath = 'C:\\Music\\Artist\\Source\\01 - Selected.flac';
  const album = {
    key: 'artist::source::2000',
    name: 'Source',
    album_artist: 'Artist',
    year: 2000,
    tracks: [{ path: trackPath, album: 'Source', title: 'Selected' }],
  };
  const optimisticAlbums = [{
    ...album,
    key: 'artist::destination::2000',
    name: 'Destination',
    tracks: [{ ...album.tracks[0], album: 'Destination' }],
  }];
  const staleResponseAlbum = {
    ...album,
    preview_only: true,
    track_count_preview: 15,
    tracks: [],
  };
  const terminalPayload = {
    ok: true,
    save_task_id: 'terminal-refresh-task',
    save_task_status: 'completed',
    requires_view_refresh: true,
    updated_albums: [staleResponseAlbum],
  };
  const applyCalls = [];
  const watchedTasks = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: 'Destination' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return optimisticAlbums; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView(albums, options) {
      applyCalls.push({ albums, options });
      return albums;
    },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    async watchSaveTask(taskId, options) {
      watchedTasks.push({ taskId, options });
    },
    async fetch() {
      return {
        ok: true,
        async json() { return terminalPayload; },
      };
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(
    applyCalls.length,
    1,
    'the completed response must not overwrite the published optimistic gallery with stale fragments',
  );
  assert.strictEqual(applyCalls[0].albums, optimisticAlbums);
  assert.equal(watchedTasks.length, 1);
  assert.equal(watchedTasks[0].taskId, terminalPayload.save_task_id);
  assert.strictEqual(watchedTasks[0].options.terminalPayload, terminalPayload);
});

test('queued tag edit retains its initial optimistic render until the save-task watcher reconciles differing response albums', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [{ path: trackPath, album: 'Album', album_artist: 'Artist', year: 2000 }],
  };
  const optimisticAlbum = { ...album, name: 'Optimistic Rename' };
  const responseAlbum = { ...album, name: 'Saved Rename' };
  const renderCalls = [];
  const eventSequence = [];
  const watchedTasks = [];
  let releaseResponse;
  const closedModal = { hidden: true };
  const galleryScroll = { scrollTop: 9040, scrollLeft: 11 };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById(id) {
        return id === 'albums-scroll' ? galleryScroll : closedModal;
      },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: 'Saved Rename' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [optimisticAlbum]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() {},
    updateOpenTrackModalAfterTagEdit() {},
    renderView(options) {
      renderCalls.push(options);
      eventSequence.push('render');
    },
    buildApiUrl() { return '/api/library?selected_artist=DDT'; },
    virtualGrid: { getUserScrollIntentGeneration: () => 7 },
    showRepairAlert() {},
    watchSaveTask(taskId, options) {
      watchedTasks.push({ taskId, options });
      eventSequence.push('watch');
    },
    fetch() {
      return new Promise((resolve) => {
        releaseResponse = () => resolve({
          ok: true,
          async json() {
            return {
              ok: true,
              save_task_id: 'save-task-coordinate-reconciliation',
              updated_albums: [responseAlbum],
            };
          },
        });
      });
    },
  });
  context.state.view.search_context = { selected_artist_source: 'auto_top_match', artist_name_match_artists: [] };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };
  context.openTagEditConfirmModal();
  galleryScroll.scrollTop = 9592;
  galleryScroll.scrollLeft = 37;

  const confirmation = context.confirmManualTagEdit();
  await Promise.resolve();
  const pendingOptimisticEntries = Object.values(
    context.state.utility?.pendingProblematicSaveTasks || {},
  );
  assert.equal(
    pendingOptimisticEntries.length,
    1,
    'the optimistic album must be navigable while the edit request is still pending',
  );
  assert.strictEqual(pendingOptimisticEntries[0].optimisticAlbums[0], optimisticAlbum);
  context.state.view.search_context = { selected_artist_source: 'requested_artist' };
  releaseResponse();
  await confirmation;

  assert.equal(
    renderCalls.length,
    1,
    'the queued POST response must not replace and rerender the optimistic gallery before save-task reconciliation',
  );
  assert.deepEqual(
    renderCalls.map((options) => JSON.parse(JSON.stringify(options))),
    [
      {
        preserveScroll: true,
        preserveAbsoluteScroll: true,
        preserveMountedGalleryChildren: true,
        absoluteScrollPosition: { scrollLeft: 11, scrollTop: 9040 },
      },
    ],
    'the initial structural render must preserve exact coordinates while patching mounted cards by identity',
  );
  assert.deepEqual(eventSequence, ['render', 'watch']);
  assert.equal(watchedTasks[0].options.originatingViewRequestUrl, '/api/library?selected_artist=DDT');
  assert.equal(watchedTasks[0].options.absoluteScrollOwnerGeneration, 7);
});

test('pending problematic navigation ownership includes only directly edited track paths', () => {
  const editedPath = 'C:\\Music\\Artist\\Album\\01 - Edited.flac';
  const untouchedPath = 'C:\\Music\\Artist\\Album\\02 - Untouched.flac';
  const album = {
    key: 'artist::album',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [
      { path: editedPath, album: 'Album', title: 'Edited' },
      { path: untouchedPath, album: 'Album', title: 'Untouched' },
    ],
  };
  const context = loadHelper([album]);

  const pending = context.registerPendingProblematicOptimisticEdit(
    album,
    [{ ...album, name: 'Album Split' }],
    { [editedPath]: { album: 'Album Split' } },
  );

  assert.deepEqual(
    Array.from(pending.entry.trackPaths),
    [editedPath],
    'an older edit on another track must not own navigation for this track',
  );
  pending.settle();
});

test('successful tag edit without a save task settles its optimistic mutation claim', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album' }],
  };
  const updatedAlbum = { ...album, name: 'Renamed' };
  const mutationClaim = { id: 'tag-edit-no-task-claim' };
  const settledClaims = [];
  const releasedClaims = [];
  const watchedTasks = [];
  const problematicAlbum = { ...updatedAlbum, problem_reasons: ['Missing cover'] };
  const problematicCalls = [];
  const applyCalls = [];
  const tagEdits = {
    [trackPath]: {
      album: 'Renamed',
      album_artist: 'Explicit Artist',
    },
  };
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return tagEdits;
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [updatedAlbum]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView(albums, options) {
      applyCalls.push({ albums, options });
      return albums;
    },
    updateOpenTrackModalAfterTagEdit() {},
    applyRepairResultToProblematicFiles(...args) { problematicCalls.push(args); },
    renderView() {},
    showRepairAlert() {},
    claimTagEditViewMutation() { return mutationClaim; },
    tagEditViewMutationStillOwnsResources(claim) {
      assert.strictEqual(claim, mutationClaim);
      return true;
    },
    settleTagEditViewMutation(claim) { settledClaims.push(claim); },
    releaseFailedTagEditViewMutation(claim) { releasedClaims.push(claim); },
    watchSaveTask(...args) { watchedTasks.push(args); },
    async fetch() {
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            updated_albums: [updatedAlbum],
            updated_problematic_album: problematicAlbum,
          };
        },
      };
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.deepEqual(settledClaims, [mutationClaim]);
  assert.deepEqual(releasedClaims, []);
  assert.deepEqual(watchedTasks, []);
  assert.deepEqual(problematicCalls, [[album, problematicAlbum]]);
  assert.equal(applyCalls.length, 2);
  assert.deepEqual(
    applyCalls.map(({ options }) => options.tagEdits),
    [tagEdits, tagEdits],
    'optimistic and immediate finalized reconciliation need the exact edits for targeted group migration',
  );
});

test('successful tag edit installs committed values before finalized album reconciliation', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Original' }],
  };
  const optimisticEdits = { [trackPath]: { title: 'Optimistic' } };
  const committedValues = { [trackPath]: { title: 'Committed' } };
  const reconciledEdits = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() { return optimisticEdits; },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues(_album, edits) { reconciledEdits.push(edits); },
    applyUpdatedAlbumsToCurrentView(_albums, options) {
      if (options.tagEdits) reconciledEdits.push(options.tagEdits);
      return [album];
    },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    claimTagEditViewMutation() { return {}; },
    tagEditViewMutationStillOwnsResources() { return true; },
    settleTagEditViewMutation() {},
    releaseFailedTagEditViewMutation() {},
    async fetch() {
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            committed_values: committedValues,
            updated_albums: [album],
          };
        },
      };
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.deepEqual(
    reconciledEdits.map((value) => JSON.parse(JSON.stringify(value))),
    [optimisticEdits, committedValues, committedValues],
  );
});

test('completed save-task response reconciles immediately without starting a watcher', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Original' }],
  };
  const committedValues = { [trackPath]: { title: 'Committed' } };
  const finalizedAlbum = { ...album, tracks: [{ ...album.tracks[0], title: 'Committed' }] };
  const applyCalls = [];
  const problematicCalls = [];
  const watchedTasks = [];
  const settledClaims = [];
  const alerts = [];
  const closedModal = { hidden: true };
  const mutationClaim = {};
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() { return committedValues; },
    buildOptimisticUpdatedAlbumsFromEdits() { return [finalizedAlbum]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues() {},
    applyUpdatedAlbumsToCurrentView(...args) {
      applyCalls.push(args);
      return [finalizedAlbum];
    },
    updateOpenTrackModalAfterTagEdit() {},
    applyRepairResultToProblematicFiles(...args) { problematicCalls.push(args); },
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    claimTagEditViewMutation() { return mutationClaim; },
    tagEditViewMutationStillOwnsResources() { return true; },
    settleTagEditViewMutation(claim) { settledClaims.push(claim); },
    releaseFailedTagEditViewMutation() {},
    watchSaveTask(...args) { watchedTasks.push(args); },
    async fetch() {
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            save_task_id: 'completed-save-task',
            save_task_status: 'completed',
            committed_values: committedValues,
            updated_albums: [finalizedAlbum],
            updated_problematic_album: null,
          };
        },
      };
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(applyCalls.length, 2, 'optimistic and completed authoritative albums both apply');
  assert.deepEqual(problematicCalls, [[album, null]]);
  assert.deepEqual(watchedTasks, []);
  assert.deepEqual(settledClaims, [mutationClaim]);
  assert.deepEqual(JSON.parse(JSON.stringify(alerts)), [
    [
      'Updating 1 track in “Album”.',
      'info',
      2000,
      { title: 'Saving tags', dismissible: false },
    ],
    [
      'Saved changes to 1 track in “Album”.',
      'success',
      8000,
      { title: 'Tags updated' },
    ],
  ]);
});

// EDIT-TAGS-PARTIAL-SAVE (owner decision, 2026-12-08): the tracks that could be saved are saved; the alert names the
// tracks that were not, links to Log History, and the Gallery shows what persisted (unsaved tracks keep old values).
function loadPartialSaveHelper(responseOverrides = {}) {
  const paths = ['01 - Kept.mp3', '02 - Cut.mp3', '03 - Also Kept.mp3'].map((name) => `C:\\Music\\Artist\\Album\\${name}`);
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: paths.map((path, index) => ({ path, album: 'Album', title: ['Kept', 'Cut Song', 'Also Kept'][index], genre: 'Rock' })),
  };
  const updates = Object.fromEntries(paths.map((path) => [path, { genre: 'Jazz' }]));
  const committedValues = { [paths[0]]: { genre: 'Jazz' }, [paths[2]]: { genre: 'Jazz' } };
  const logEntry = { id: 'tag-edit-failure-77', action: 'Tag edit failed', file_names: ['02 - Cut.mp3'] };
  const calls = { alerts: [], history: [], nonAlbumEdits: [], optimisticEdits: [], applied: [], watched: [], installed: [] };
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() { return updates; },
    buildOptimisticUpdatedAlbumsFromEdits(_album, edits) { calls.optimisticEdits.push(edits); return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues(_album, values) { calls.installed.push(values); },
    applyUpdatedAlbumsToCurrentView(albums, options) { calls.applied.push(options.tagEdits); return albums; },
    applyTagEditsToNonAlbumView(_album, edits) { calls.nonAlbumEdits.push(edits); },
    updateOpenTrackModalAfterTagEdit() {},
    applyRepairResultToProblematicFiles() {},
    renderView() {},
    showRepairAlert(...args) { calls.alerts.push(args); },
    async prependUtilityLogHistoryEntry(entry) { calls.history.push(entry); },
    watchSaveTask(...args) { calls.watched.push(args); },
    async fetch() {
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            save_task_id: 'partial-save-task',
            save_task_status: 'completed',
            committed_values: committedValues,
            updated_albums: [album],
            unsaved_tracks: [{ path: paths[1], title: 'Cut Song', file_name: '02 - Cut.mp3', reason: 'the file is missing' }],
            unsaved_log_entry: logEntry,
            ...responseOverrides,
          };
        },
      };
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };
  return { context, calls, paths, logEntry };
}

const PARTIAL_SAVE_ALERT = [
  'Saved changes to 2 of 3 tracks in “Album”. Not saved: “Cut Song”.',
  'warning',
  null,
  { title: 'Some tracks not saved', logHistoryEntryId: 'tag-edit-failure-77', logHistoryLink: true },
];

test('FTC-TAGS-045 a partly saved edit names the unsaved track, links to Log History and keeps its old values', async () => {
  const { context, calls, paths, logEntry } = loadPartialSaveHelper();

  await context.confirmManualTagEdit();

  assert.deepEqual(JSON.parse(JSON.stringify(calls.alerts.at(-1))), PARTIAL_SAVE_ALERT);
  assert.equal(calls.alerts.filter(([, , , options]) => options?.title === 'Tags updated').length, 0);
  assert.doesNotMatch(JSON.stringify(calls.alerts), /C:\\\\Music/);
  assert.deepEqual(calls.history, [logEntry]);
  // The unsaved track goes back to its old genre; the saved ones keep theirs.
  assert.deepEqual(JSON.parse(JSON.stringify(calls.nonAlbumEdits.at(-1))), { [paths[1]]: { genre: 'Rock' } });
  assert.deepEqual(JSON.parse(JSON.stringify(calls.optimisticEdits.at(-1))), {
    [paths[0]]: { genre: 'Jazz' }, [paths[2]]: { genre: 'Jazz' },
  });
  assert.deepEqual(Object.keys(calls.applied.at(-1)).sort(), [paths[0], paths[2]]);
});

test('FTC-TAGS-045 a partly saved edit that refreshes the view hands the unsaved-tracks alert to the save watch', async () => {
  const { context, calls } = loadPartialSaveHelper({ requires_view_refresh: true });

  await context.confirmManualTagEdit();

  assert.equal(calls.watched.length, 1);
  const { tagEditAlert } = calls.watched[0][1];
  assert.deepEqual(JSON.parse(JSON.stringify(tagEditAlert.unsaved)), {
    message: PARTIAL_SAVE_ALERT[0],
    options: PARTIAL_SAVE_ALERT[3],
  });
});

// BUGFIX-05 / UI-5 (owner, 2026-11-24 and 2026-12-11): a lookup notification opens the release chooser while its
// album is split and Cover Look Up of the merged album once it is one again. These run the real Edit Tags save,
// the real optimistic album builder and the real Cover Look Up notification state on the owner's ДДТ "Ремиксы"
// shape, including a split whose missing file is not saved (EDIT-TAGS-PARTIAL-SAVE): the notification follows
// what the save wrote, never the tracks it could not write.
const coverLookupModalSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'cover-lookup-modal-and-drawer.js'),
  'utf8',
);

function loadRemixesNotificationFlow() {
  const paths = ['01', '02', '03', '04', '05'].map((number) => `N:\\Music\\ДДТ\\Ремиксы\\${number}.mp3`);
  const track = (path, album, year) => ({ path, album, album_artist: 'ДДТ', year, title: path.slice(-6, -4) });
  const albumOf = (id, name, year, trackPaths) => ({
    album_id: id,
    id,
    key: `ддт::${name.toLowerCase()}::year::${year}`,
    name,
    album_artist: 'ДДТ',
    year,
    tracks: trackPaths.map((path) => track(path, name, year)),
  });
  const original = albumOf(1274944, 'Ремиксы', 2000, paths);
  const surfaces = [];
  let nextChoice = null;
  let chosenId = null;
  let pendingSave = null;
  const closedModal = { hidden: true, classList: { add() {}, remove() {}, toggle() {} }, removeAttribute() {}, setAttribute() {} };
  const context = loadHelper([original], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
      querySelectorAll() { return []; },
    },
    window: {},
    HTMLButtonElement: class {},
    URLSearchParams,
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    findVisibleAlbumByTrackPaths() { return null; },
    formatAlbumDuration() { return ''; },
    formatCanonicalAlbumDuration() { return ''; },
    getAlbumTrackPaths(album) { return new Set((album?.tracks || []).map((item) => item.path)); },
    applyUpdatedAlbumsToCurrentView(albums) { return albums; },
    updateOpenTrackModalAfterTagEdit() {},
    applyRepairResultToProblematicFiles() {},
    renderView() {},
    showRepairAlert() {},
    async prependUtilityLogHistoryEntry() {},
    watchSaveTask() {},
    persistCoverLookupNotificationTasks() {},
    async fetch(url) {
      if (url !== '/utilities/edit-tags') return { ok: false, async json() { return {}; } };
      const { response } = pendingSave;
      return { ok: true, async json() { return { ok: true, save_task_id: '', ...response }; } };
    },
  });
  vm.runInContext(utilityLoaderSource, context);
  vm.runInContext(coverLookupModalSource, context);
  // Shells around the save and the notification state: the surface a click shows is what these record.
  Object.assign(context, {
    buildChangedTagEditorUpdates() { return pendingSave.updates; },
    applyTagEditsToNonAlbumView() {},
    renderCoverLookupDrawer() {},
    renderCoverLookupModal() {},
    ensureCoverLookupPolling() {},
    async refreshCoverLookupGallery() {},
    async loadOrderedCoverSelectionForAlbum() {},
    presentMobileCoverLookupPage() {},
    buildCoverLookupSplitReleaseItemsHtml(releases) {
      surfaces.push({
        surface: 'chooser',
        releases: releases.map((release) => `${release.name} ${release.year} ${(release.tracks || []).length}`),
      });
      // The row the owner clicks: its id is the release's album id, or its key while it has none.
      const chosen = releases.find((release) => release.name === nextChoice);
      chosenId = chosen ? String(chosen.album_id || chosen.key) : null;
      return '';
    },
    async showAppFormDialog() { return chosenId; },
  });
  context.state.coverLookup = { tasks: [], modal: { pastedImages: [] } };

  const save = async (album, updates, { unsavedPaths = [], updatedAlbums }) => {
    pendingSave = {
      updates,
      response: {
        updated_albums: updatedAlbums,
        ...(unsavedPaths.length ? {
          unsaved_tracks: unsavedPaths.map((path) => ({ path, title: path.slice(-6, -4), reason: 'the file is missing' })),
        } : {}),
      },
    };
    context.state.tagEditor = { album, tracks: album.tracks, values: {} };
    await context.confirmManualTagEdit();
  };
  // A click on the notification card: the release chooser, or Cover Look Up of one album.
  const open = async (taskId, { choose = null } = {}) => {
    const task = context.state.coverLookup.tasks.find((item) => item.id === taskId);
    const before = surfaces.length;
    nextChoice = choose;
    context.state.coverLookup.modal.album = null;
    await context.openCoverLookupModal(task.album_payload, { taskId });
    const chooser = surfaces.slice(before).find((item) => item.surface === 'chooser');
    const album = context.state.coverLookup.modal.album;
    return JSON.parse(JSON.stringify({
      chooser: chooser?.releases || null,
      lookup: album ? `${album.name} ${album.year} ${(album.tracks || []).length}` : null,
    }));
  };
  const addTask = (id, album) => {
    context.state.coverLookup.tasks.push({ id, album: album.name, album_payload: album });
  };
  return { context, paths, original, albumOf, save, open, addTask };
}

// The owner's split: three tracks become "Ремиксы2" (2005); 03 is missing from disk, so only 04 and 05 move.
async function splitRemixes(flow, { allSaved = false } = {}) {
  const { paths, albumOf, original, save } = flow;
  const moved = allSaved ? paths.slice(2) : paths.slice(3);
  const kept = paths.filter((path) => !moved.includes(path));
  await save(original, Object.fromEntries(paths.slice(2).map((path) => [path, { album: 'Ремиксы2', year: '2005' }])), {
    unsavedPaths: allSaved ? [] : [paths[2]],
    updatedAlbums: [albumOf(1274944, 'Ремиксы', 2000, kept), albumOf(1236132, 'Ремиксы2', 2005, moved)],
  });
  return albumOf(1236132, 'Ремиксы2', 2005, moved);
}

// The owner's merge: Edit Tags on the "Ремиксы2" card the gallery shows, album and year back.
async function mergeRemixes(flow, splitAlbum) {
  const { paths, albumOf, save } = flow;
  await save(
    splitAlbum,
    Object.fromEntries(splitAlbum.tracks.map(({ path }) => [path, { album: 'Ремиксы', year: '2000' }])),
    { updatedAlbums: [albumOf(1274944, 'Ремиксы', 2000, paths)] },
  );
}

for (const allSaved of [true, false]) {
  const label = allSaved ? 'every split file saved' : 'a missing file left unsaved';
  test(`BUGFIX-05 case 1 (${label}): search, split - the notification opens the release chooser of the saved split`, async () => {
    const flow = loadRemixesNotificationFlow();
    flow.addTask('remixes', flow.original);
    await splitRemixes(flow, { allSaved });
    assert.deepEqual(
      (await flow.open('remixes')).chooser,
      allSaved ? ['Ремиксы 2000 2', 'Ремиксы2 2005 3'] : ['Ремиксы 2000 3', 'Ремиксы2 2005 2'],
    );
  });

  test(`BUGFIX-05 case 2 (${label}): search, split, don't choose, merge - Cover Look Up of the merged album, no chooser`, async () => {
    const flow = loadRemixesNotificationFlow();
    flow.addTask('remixes', flow.original);
    const splitAlbum = await splitRemixes(flow, { allSaved });
    assert.ok((await flow.open('remixes')).chooser);
    await mergeRemixes(flow, splitAlbum);
    assert.deepEqual(await flow.open('remixes'), { chooser: null, lookup: 'Ремиксы 2000 5' });
  });

  test(`UI-5 / BUGFIX-05 case 3 (${label}): split, choose Ремиксы2, merge - Cover Look Up of the merged album`, async () => {
    const flow = loadRemixesNotificationFlow();
    flow.addTask('remixes', flow.original);
    const splitAlbum = await splitRemixes(flow, { allSaved });
    assert.deepEqual(await flow.open('remixes', { choose: 'Ремиксы2' }), {
      chooser: allSaved ? ['Ремиксы 2000 2', 'Ремиксы2 2005 3'] : ['Ремиксы 2000 3', 'Ремиксы2 2005 2'],
      lookup: `Ремиксы2 2005 ${allSaved ? 3 : 2}`,
    });
    await mergeRemixes(flow, splitAlbum);
    assert.deepEqual(await flow.open('remixes'), { chooser: null, lookup: 'Ремиксы 2000 5' });
  });

  test(`BUGFIX-05 case 4 (${label}): a search on the split's second album, then merge - Cover Look Up of the merged album`, async () => {
    const flow = loadRemixesNotificationFlow();
    const splitAlbum = await splitRemixes(flow, { allSaved });
    flow.addTask('remixes2', splitAlbum);
    await mergeRemixes(flow, splitAlbum);
    assert.deepEqual(await flow.open('remixes2'), { chooser: null, lookup: 'Ремиксы 2000 5' });
  });

  test(`BUGFIX-05 case 5 (${label}): split, merge, split, merge - chooser, lookup, chooser, lookup`, async () => {
    const flow = loadRemixesNotificationFlow();
    flow.addTask('remixes', flow.original);
    const seen = [];
    for (let round = 0; round < 2; round += 1) {
      const splitAlbum = await splitRemixes(flow, { allSaved });
      seen.push((await flow.open('remixes')).chooser ? 'chooser' : 'lookup');
      await mergeRemixes(flow, splitAlbum);
      seen.push((await flow.open('remixes')).chooser ? 'chooser' : 'lookup');
    }
    assert.deepEqual(seen, ['chooser', 'lookup', 'chooser', 'lookup']);
  });

  for (const choice of ['Ремиксы', 'Ремиксы2']) {
    // Owner (2026-12-11, Sandbox1): a chosen release owns the notification; reopening it never asks again.
    test(`BUGFIX-05 (${label}): split, choose ${choice} - reopening the notification opens Cover Look Up of ${choice}`, async () => {
      const flow = loadRemixesNotificationFlow();
      flow.addTask('remixes', flow.original);
      await splitRemixes(flow, { allSaved });
      const first = await flow.open('remixes', { choose: choice });
      assert.ok(first.chooser);
      assert.match(first.lookup, new RegExp(`^${choice} `));
      assert.deepEqual(await flow.open('remixes'), { chooser: null, lookup: first.lookup });
    });
  }
}

test('the unsaved-tracks alert names at most five tracks, by title or else file name', () => {
  const { context } = loadPartialSaveHelper();
  const unsaved = Array.from({ length: 7 }, (_, index) => ({
    title: index === 0 ? '' : `Song ${index}`, file_name: `0${index} - file.mp3`,
  }));

  assert.equal(
    context.buildUnsavedTracksAlertMessage({ name: 'Album' }, 9, unsaved),
    'Saved changes to 2 of 9 tracks in “Album”. Not saved: “00 - file.mp3”, “Song 1”, “Song 2”, “Song 3”, “Song 4” and 2 more.',
  );
});

test('completed refresh-required response gives its terminal payload to canonical reconciliation before Saved', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Original' }],
  };
  const events = [];
  const settledClaims = [];
  const closedModal = { hidden: true };
  const mutationClaim = {};
  const terminalPayload = {
    ok: true,
    save_task_id: 'completed-refresh-task',
    save_task_status: 'completed',
    requires_view_refresh: true,
    committed_values: { [trackPath]: { title: 'Committed' } },
    updated_albums: [],
  };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { title: 'Committed' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues() {},
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(message) { events.push(['alert', message]); },
    claimTagEditViewMutation() { return mutationClaim; },
    tagEditViewMutationStillOwnsResources() { return true; },
    settleTagEditViewMutation(claim) { settledClaims.push(claim); },
    releaseFailedTagEditViewMutation() {},
    async watchSaveTask(taskId, options) {
      events.push(['watch', taskId, options.tagEdits, options.terminalPayload]);
      context.settleTagEditViewMutation(options.tagEditMutationClaim);
    },
    async fetch() {
      return {
        ok: true,
        async json() {
          return terminalPayload;
        },
      };
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.deepEqual(
    events.slice(-1).map((event) => JSON.parse(JSON.stringify(event))),
    [
      [
        'watch',
        'completed-refresh-task',
        { [trackPath]: { title: 'Committed' } },
        terminalPayload,
      ],
    ],
  );
  assert.deepEqual(settledClaims, [mutationClaim]);
});

test('refresh-required response without save task delegates terminal canonical reconciliation', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    id: 58,
    key: 'artist::album',
    name: 'Album',
    album_artist: 'Artist',
    year: 2004,
    tracks: [{ path: trackPath, album: 'Album', title: 'Original' }],
  };
  const closedModal = { hidden: true };
  const mutationClaim = {};
  const watchCalls = [];
  const terminalPayload = {
    ok: true,
    save_task_status: 'completed',
    requires_view_refresh: true,
    committed_values: { [trackPath]: { year: '2014' } },
    updated_albums: [],
    destination_album_id: 401,
    destination_artist: 'Artist',
    inventory_mutation_revision: 1,
  };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { year: '2014' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues() {},
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    claimTagEditViewMutation() { return mutationClaim; },
    tagEditViewMutationStillOwnsResources() { return true; },
    settleTagEditViewMutation() {},
    watchSaveTask(...args) { watchCalls.push(args); },
    fetch: async () => ({
      ok: true,
      async json() { return terminalPayload; },
    }),
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(watchCalls.length, 1);
  assert.match(watchCalls[0][0], /^optimistic-tag-edit-/);
  assert.deepEqual(
    JSON.parse(JSON.stringify(watchCalls[0][1].terminalPayload)),
    terminalPayload,
  );
  assert.equal(watchCalls[0][1].tagEditMutationClaim, mutationClaim);
});

test('completed tag edit with reconciliation warning confirms save without a frozen or failure alert', async () => {
  const trackPath = 'C:\\Music\\Ovderhead\\Telepathic Minds\\01.flac';
  const album = {
    key: 'album:telepathic-minds-old',
    name: 'Telepathic Minds',
    album_artist: 'Ovderhead',
    tracks: [{ path: trackPath, artist: 'Ovderhead', album_artist: 'Ovderhead' }],
  };
  const tagEditorOverlay = { hidden: false };
  const confirmOverlay = { hidden: false };
  const alerts = [];
  const terminalPayload = {
    ok: true,
    save_task_id: 'completed-warning-task',
    save_task_status: 'completed',
    requires_view_refresh: true,
    reconciliation_pending: true,
    warnings: ['Canonical album reconciliation unavailable after persistence committed.'],
    destination_artist: 'Overhead',
    destination_album_key: 'album:telepathic-minds',
    orphaned_source_artists: ['Ovderhead'],
    updated_albums: [],
  };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return null; },
    },
    getTagEditConfirmElements() { return { overlay: confirmOverlay }; },
    getTagEditorElements() { return { overlay: tagEditorOverlay }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { artist: 'Overhead', album_artist: 'Overhead' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    claimTagEditViewMutation() { return {}; },
    tagEditViewMutationStillOwnsResources() { return true; },
    settleTagEditViewMutation() {},
    releaseFailedTagEditViewMutation() {},
    async watchSaveTask() {
      alerts.push([
        'Saved changes to 1 track in “Telepathic Minds”. Canonical album reconciliation unavailable after persistence committed.',
        'warning',
        8000,
        { title: 'Tags saved with warning', dismissible: true },
      ]);
    },
    async fetch() {
      return {
        ok: true,
        async json() { return terminalPayload; },
      };
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(tagEditorOverlay.hidden, true);
  assert.equal(confirmOverlay.hidden, true);
  assert.equal(alerts.some((alert) => alert[1] === 'error'), false);
  assert.equal(alerts.filter((alert) => alert[1] === 'warning').length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(alerts.at(-1))), [
    'Saved changes to 1 track in “Telepathic Minds”. Canonical album reconciliation unavailable after persistence committed.',
    'warning',
    8000,
    { title: 'Tags saved with warning', dismissible: true },
  ]);
});

test('completed loose-track membership edit refreshes canonically even when finalized albums are returned', async () => {
  const selectedPath = 'C:\\Music\\Folkstone\\ballad.mp3';
  const siblingPath = 'C:\\Music\\Folkstone\\goose.mp3';
  const looseCollection = {
    key: 'folkstone::non-album',
    name: 'Non-album tracks',
    album_artist: 'Folkstone',
    tag_editor_collection: true,
    tracks: [
      { path: selectedPath, album: 'Folkstone', exception_type: 'Non-album rarity' },
      { path: siblingPath, album: '', exception_type: '' },
    ],
  };
  const finalizedFolkstone = {
    key: 'folkstone::folkstone',
    name: 'Folkstone',
    album_artist: 'Folkstone',
    tracks: [{ path: selectedPath, album: 'Folkstone', exception_type: '' }],
  };
  const events = [];
  const requestBodies = [];
  const closedModal = { hidden: true };
  const context = loadHelper([looseCollection], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [selectedPath]: { exception_type: '' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [looseCollection]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues() {},
    applyUpdatedAlbumsToCurrentView() { return [finalizedFolkstone]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(message) { events.push(['alert', message]); },
    claimTagEditViewMutation() { return {}; },
    tagEditViewMutationStillOwnsResources() { return true; },
    settleTagEditViewMutation() {},
    releaseFailedTagEditViewMutation() {},
    async watchSaveTask(taskId) { events.push(['watch', taskId]); },
    async fetch(_url, options) {
      requestBodies.push(JSON.parse(options.body));
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            save_task_id: 'completed-loose-membership-task',
            save_task_status: 'completed',
            requires_view_refresh: true,
            committed_values: { [selectedPath]: { exception_type: '' } },
            updated_albums: [finalizedFolkstone],
          };
        },
      };
    },
  });
  context.state.tagEditor = {
    album: looseCollection,
    tracks: looseCollection.tracks,
    values: {},
  };

  await context.confirmManualTagEdit();

  assert.equal(
    Object.prototype.hasOwnProperty.call(requestBodies[0], 'problematic_files_origin'),
    false,
    'Album Details edits must omit the Problematic Files origin flag entirely.',
  );
  assert.deepEqual(events.slice(-2), [
    ['alert', 'Updating 1 track in “Non-album tracks”.'],
    ['watch', 'completed-loose-membership-task'],
  ]);

  closedModal.hidden = false;
  context.state.utility = {
    activeTab: 'problematic-files',
    selectedProblematicKey: 'folkstone::problematic',
  };
  context.state.tagEditor = {
    album: looseCollection,
    tracks: looseCollection.tracks,
    values: {},
  };

  await context.confirmManualTagEdit();

  assert.equal(requestBodies[1].problematic_files_origin, true);
});

test('an older tag-edit response cannot reconcile after a newer edit starts', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Original' }],
  };
  const installedValues = [];
  const responseResolvers = [];
  let currentResourceClaim = null;
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { title: 'Edited' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues(_album, values) { installedValues.push(values); },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    claimTagEditViewMutation() {
      currentResourceClaim = {};
      return currentResourceClaim;
    },
    tagEditViewMutationStillOwnsResources(claim) { return claim === currentResourceClaim; },
    settleTagEditViewMutation() {},
    releaseFailedTagEditViewMutation() {},
    fetch() {
      return new Promise((resolve) => responseResolvers.push(resolve));
    },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  const older = context.confirmManualTagEdit();
  await Promise.resolve();
  const newer = context.confirmManualTagEdit();
  await Promise.resolve();
  responseResolvers[1]({
    ok: true,
    async json() {
      return {
        ok: true,
        committed_values: { [trackPath]: { title: 'Newer' } },
        updated_albums: [album],
      };
    },
  });
  await newer;
  responseResolvers[0]({
    ok: true,
    async json() {
      return {
        ok: true,
        committed_values: { [trackPath]: { title: 'Older' } },
        updated_albums: [album],
      };
    },
  });
  await older;

  assert.deepEqual(
    installedValues.map((value) => JSON.parse(JSON.stringify(value))),
    [{ [trackPath]: { title: 'Newer' } }],
  );
});

test('overlapping unrelated tag edits reconcile successes and roll back failures independently', async () => {
  const firstPath = 'C:\\Music\\Artist A\\Album A\\01 - First.flac';
  const secondPath = 'C:\\Music\\Artist B\\Album B\\01 - Second.flac';
  const firstAlbum = {
    key: 'artist-a::album-a::2000',
    name: 'Album A',
    album_artist: 'Artist A',
    tracks: [{ path: firstPath, album: 'Album A', title: 'First' }],
  };
  const secondAlbum = {
    key: 'artist-b::album-b::2001',
    name: 'Album B',
    album_artist: 'Artist B',
    tracks: [{ path: secondPath, album: 'Album B', title: 'Second' }],
  };
  const responseResolvers = [];
  const installedValues = [];
  const restoredSnapshots = [];
  const appliedAlbumCalls = [];
  const closedModal = { hidden: true };
  const context = loadHelper([firstAlbum, secondAlbum], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates(album) {
      const path = album.tracks[0].path;
      return { [path]: { title: `Edited ${album.name}` } };
    },
    buildOptimisticUpdatedAlbumsFromEdits(album) { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    installCommittedTagValues(album, values) {
      installedValues.push({ album: album.key, values: JSON.parse(JSON.stringify(values)) });
    },
    applyViewPayload(snapshot) { restoredSnapshots.push(snapshot); },
    applyUpdatedAlbumsToCurrentView(albums, options = {}) {
      appliedAlbumCalls.push({ albums, options });
      return albums;
    },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    claimTagEditViewMutation(album) { return { albumKey: album.key }; },
    tagEditViewMutationStillOwnsResources() { return true; },
    settleTagEditViewMutation() {},
    releaseFailedTagEditViewMutation() {},
    fetch() { return new Promise((resolve) => responseResolvers.push(resolve)); },
  });

  context.state.tagEditor = { album: firstAlbum, tracks: firstAlbum.tracks, values: {} };
  const firstRequest = context.confirmManualTagEdit();
  await Promise.resolve();
  context.state.tagEditor = { album: secondAlbum, tracks: secondAlbum.tracks, values: {} };
  const secondRequest = context.confirmManualTagEdit();
  await Promise.resolve();

  responseResolvers[1]({
    ok: true,
    async json() {
      return {
        ok: true,
        committed_values: { [secondPath]: { title: 'Committed Second' } },
        updated_albums: [secondAlbum],
      };
    },
  });
  await secondRequest;
  responseResolvers[0]({
    ok: true,
    async json() {
      return {
        ok: true,
        committed_values: { [firstPath]: { title: 'Committed First' } },
        updated_albums: [firstAlbum],
      };
    },
  });
  await firstRequest;

  assert.deepEqual(installedValues, [
    {
      album: secondAlbum.key,
      values: { [secondPath]: { title: 'Committed Second' } },
    },
    {
      album: firstAlbum.key,
      values: { [firstPath]: { title: 'Committed First' } },
    },
  ]);
  appliedAlbumCalls.length = 0;

  context.state.tagEditor = { album: firstAlbum, tracks: firstAlbum.tracks, values: {} };
  const failedFirstRequest = context.confirmManualTagEdit();
  await Promise.resolve();
  context.state.tagEditor = { album: secondAlbum, tracks: secondAlbum.tracks, values: {} };
  const laterSecondRequest = context.confirmManualTagEdit();
  await Promise.resolve();
  responseResolvers[3]({
    ok: true,
    async json() {
      return {
        ok: true,
        committed_values: { [secondPath]: { title: 'Later Second' } },
        updated_albums: [secondAlbum],
      };
    },
  });
  await laterSecondRequest;
  responseResolvers[2]({
    ok: false,
    async json() { return { ok: false, error: 'First unrelated edit failed.' }; },
  });
  await failedFirstRequest;

  assert.deepEqual(
    restoredSnapshots,
    [],
    'a failed unrelated edit must not restore the whole pre-request view over a later commit',
  );
  const rollbackCall = appliedAlbumCalls.at(-1);
  assert.equal(rollbackCall.albums.length, 1);
  assert.deepEqual(
    JSON.parse(JSON.stringify(rollbackCall.albums[0])),
    firstAlbum,
    'the failed request must roll back only its owned album',
  );
  assert.equal(rollbackCall.options.skipRender, true);
  assert.equal(rollbackCall.options.preserveScroll, true);
  assert.deepEqual(
    JSON.parse(JSON.stringify(rollbackCall.options.originalAlbum)),
    firstAlbum,
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(rollbackCall.options.tagEdits)),
    { [firstPath]: { title: 'First' } },
  );
  assert.deepEqual(
    installedValues.at(-1),
    {
      album: secondAlbum.key,
      values: { [secondPath]: { title: 'Later Second' } },
    },
    'the unrelated later committed result must remain installed after the scoped rollback',
  );
});

test('failed Album Artist edit rolls back with the original group semantic options', async () => {
  const trackPath = 'C:\\Music\\Original Artist\\Album\\01 - Track.flac';
  const album = {
    key: 'original-artist::album::2000',
    name: 'Album',
    album_artist: 'Original Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Track' }],
  };
  const applyCalls = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album_artist: 'Failed New Artist' } };
    },
    getTrackTagInitialValues(track, originalAlbum) {
      return {
        ...track,
        album_artist: originalAlbum.album_artist,
      };
    },
    buildOptimisticUpdatedAlbumsFromEdits() {
      return [{ ...album, album_artist: 'Failed New Artist' }];
    },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView(albums, options) {
      applyCalls.push({ albums, options });
      return albums;
    },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    async fetch() {
      return {
        ok: false,
        async json() { return { ok: false, error: 'Album Artist write failed.' }; },
      };
    },
  });
  context.state.ui = { viewStateRevision: 1 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  const rollbackCall = applyCalls.at(-1);
  assert.deepEqual(JSON.parse(JSON.stringify(rollbackCall.albums)), [album]);
  assert.equal(rollbackCall.options.skipRender, true);
  assert.equal(rollbackCall.options.preserveScroll, true);
  assert.deepEqual(JSON.parse(JSON.stringify(rollbackCall.options.originalAlbum)), album);
  assert.deepEqual(
    JSON.parse(JSON.stringify(rollbackCall.options.tagEdits)),
    { [trackPath]: { album_artist: 'Original Artist' } },
  );
});

test('no-save-task tag edit does not reconcile Problematic Files after navigation or supersession', async () => {
  for (const scenario of ['navigation', 'superseded']) {
    const trackPath = `C:\\Music\\Artist\\Album\\01 - ${scenario}.flac`;
    const album = {
      key: `artist::album::${scenario}`,
      name: 'Album',
      album_artist: 'Artist',
      tracks: [{ path: trackPath, album: 'Album' }],
    };
    const updatedAlbum = { ...album, name: 'Renamed' };
    const problematicAlbum = {
      ...updatedAlbum,
      problem_reasons: ['Missing cover'],
    };
    const mutationClaim = { id: `${scenario}-claim` };
    const problematicCalls = [];
    const closedModal = { hidden: true };
    const context = loadHelper([album], {
      document: {
        body: { classList: { add() {}, remove() {} } },
        getElementById() { return closedModal; },
      },
      getTagEditConfirmElements() { return { overlay: closedModal }; },
      getTagEditorElements() { return { overlay: closedModal }; },
      buildChangedTagEditorUpdates() {
        return { [trackPath]: { album: 'Renamed' } };
      },
      buildOptimisticUpdatedAlbumsFromEdits() { return [updatedAlbum]; },
      deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
      applyUpdatedAlbumsToCurrentView(albums) { return albums; },
      updateOpenTrackModalAfterTagEdit() {},
      applyRepairResultToProblematicFiles(...args) { problematicCalls.push(args); },
      renderView() {},
      showRepairAlert() {},
      claimTagEditViewMutation() { return mutationClaim; },
      tagEditViewMutationStillOwnsResources() {
        return scenario !== 'superseded';
      },
      settleTagEditViewMutation() {},
      releaseFailedTagEditViewMutation() {},
      async fetch() {
        return {
          ok: true,
          async json() {
            if (scenario === 'navigation') {
              context.state.ui.viewStateRevision += 1;
            }
            return {
              ok: true,
              updated_albums: [updatedAlbum],
              updated_problematic_album: problematicAlbum,
            };
          },
        };
      },
    });
    context.state.ui = { viewStateRevision: 61 };
    context.state.tagEditor = { album, tracks: album.tracks, values: {} };

    await context.confirmManualTagEdit();

    assert.deepEqual(
      problematicCalls,
      [],
      `${scenario} must not let a stale no-task completion rewrite Problematic Files`,
    );
  }
});

test('manual tag edit does not apply successful origin albums after navigation during the POST', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album' }],
  };
  const optimisticAlbum = { ...album, name: 'Optimistic Rename' };
  const finalizedAlbum = { ...album, name: 'Finalized Rename' };
  const navigatedView = {
    selected_artist: 'Different Artist',
    artist_groups: [{ artist: 'Different Artist', albums: [] }],
    primary_artist_groups: [],
    family_artist_groups: [],
  };
  const applyCalls = [];
  const modalCalls = [];
  const renderCalls = [];
  const watchedTasks = [];
  const alerts = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: 'Finalized Rename' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [optimisticAlbum]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView(...args) { applyCalls.push(args); },
    updateOpenTrackModalAfterTagEdit(...args) { modalCalls.push(args); },
    renderView(...args) { renderCalls.push(args); },
    showRepairAlert(...args) { alerts.push(args); },
    watchSaveTask(...args) { watchedTasks.push(args); },
    async fetch() {
      return {
        ok: true,
        async json() {
          context.state.view = navigatedView;
          context.state.ui.viewStateRevision = 22;
          return {
            ok: true,
            save_task_id: 'save-task-after-navigation',
            updated_albums: [finalizedAlbum],
          };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 21 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(applyCalls.length, 1, 'only the pre-request optimistic mutation may run');
  assert.strictEqual(applyCalls[0][0][0], optimisticAlbum);
  assert.equal(modalCalls.length, 1, 'the completed response must not rewrite a newer modal');
  assert.equal(renderCalls.length, 1, 'the completed response must not rerender a newer view');
  assert.strictEqual(context.state.view, navigatedView);
  assert.equal(watchedTasks.length, 1);
  assert.equal(watchedTasks[0][1].originatingViewStateRevision, 21);
  assert.deepEqual(JSON.parse(JSON.stringify(alerts.at(-1))), [
    'Updating 1 track in “Album”.',
    'info',
    2000,
    { title: 'Saving tags', dismissible: false },
  ]);
});

test('manual tag edit does not restore its previous snapshot after navigation during a failed POST', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album' }],
  };
  const navigatedView = {
    selected_artist: 'Different Artist',
    artist_groups: [{ artist: 'Different Artist', albums: [] }],
    primary_artist_groups: [],
    family_artist_groups: [],
  };
  const restoredSnapshots = [];
  const renderCalls = [];
  const alerts = [];
  const persistedEntries = [];
  const mutationClaim = { id: 'failed-tag-edit-claim' };
  const releasedClaims = [];
  const logEntry = {
    id: 'tag-edit-failure-42',
    action: 'Tag edit failed',
    error: 'Immediate tag write failed for 01 - Selected.flac.',
    files: [trackPath],
  };
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: 'Failed Rename' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [{ ...album, name: 'Failed Rename' }]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() {},
    updateOpenTrackModalAfterTagEdit() {},
    applyViewPayload(...args) { restoredSnapshots.push(args); },
    renderView(...args) { renderCalls.push(args); },
    showRepairAlert(...args) { alerts.push(args); },
    claimTagEditViewMutation() { return mutationClaim; },
    releaseFailedTagEditViewMutation(claim) { releasedClaims.push(claim); },
    async prependUtilityLogHistoryEntry(entry) { persistedEntries.push(entry); },
    async fetch() {
      return {
        ok: false,
        async json() {
          context.state.view = navigatedView;
          context.state.ui.viewStateRevision = 32;
          return {
            ok: false,
            error: logEntry.error,
            log_entry: logEntry,
          };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 31 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.deepEqual(restoredSnapshots, []);
  assert.equal(renderCalls.length, 1, 'only the pre-request optimistic render may run');
  assert.strictEqual(context.state.view, navigatedView);
  assert.deepEqual(persistedEntries, [logEntry]);
  assert.equal(persistedEntries[0].error, logEntry.error);
  assert.equal(alerts.at(-1)[0], 'Failed to edit tags.');
  assert.equal(alerts.at(-1)[1], 'error');
  assert.equal(alerts.at(-1)[2], null);
  assert.equal(alerts.at(-1)[3].logHistoryEntryId, logEntry.id);
  assert.equal(alerts.at(-1)[3].logHistoryLink, true);
  assert.deepEqual(
    releasedClaims,
    [mutationClaim],
    'a failed POST must release its optimistic mutation claim even after navigation',
  );
});

// Files that left the album are skipped; the rest is saved, in amber.
test('a save that skipped files that left the album says so in amber with the saved count', () => {
  const context = loadHelper([], {});
  assert.equal(context.buildMovedFilesAlertMessage(3, ['02 - Moved.mp3']),
    'Saved 3 files. These files are no longer in this album and were not changed: 02 - Moved.mp3. Reopen the album to edit them.');
  assert.equal(context.buildMovedFilesAlertMessage(1, ['b.mp3', 'a.mp3']),
    'Saved 1 file. These files are no longer in this album and were not changed: a.mp3, b.mp3. Reopen the album to edit them.');
  const alert = { completionMessage: 'Saved changes to 4 tracks in “Album”.' };
  assert.deepEqual({ ...context.buildTagEditCompletionAlert(alert, { warnings: [] }) },
    { message: 'Saved changes to 4 tracks in “Album”.', severity: 'success', title: 'Tags updated' });
  alert.movedMessage = context.buildMovedFilesAlertMessage(3, ['02 - Moved.mp3']);
  const moved = context.buildTagEditCompletionAlert(alert, { warnings: [] });
  assert.equal(moved.message, alert.movedMessage, 'the amber message replaces the plain completion');
  assert.equal(moved.severity, 'warning');
});

test('a save whose every file left the album shows the server\'s reason', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\02 - Moved.flac';
  const album = { key: 'artist::album', name: 'Album', album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album' }] };
  const error = 'These files are no longer in this album, so nothing was changed: 02 - Moved.flac. Reopen the album to edit them.';
  const alerts = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: { body: { classList: { add() {}, remove() {} } }, getElementById() { return closedModal; } },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() { return { [trackPath]: { album: 'Renamed' } }; },
    buildOptimisticUpdatedAlbumsFromEdits() { return [{ ...album, name: 'Renamed' }]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return []; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    claimTagEditViewMutation() { return { id: 'moved-claim' }; },
    releaseFailedTagEditViewMutation() {},
    restoreTagEditorDraftAfterFailedSave() {},
    async fetch() {
      return { ok: false, status: 409,
        async json() { return { ok: false, error_code: 'tag_edit_files_moved', error }; } };
    },
  });
  context.state.ui = { viewStateRevision: 5 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(alerts.at(-1)[0], error);
  assert.equal(alerts.at(-1)[1], 'error');
});

test('a refused save re-reads the Gallery so an album an optimistic merge absorbed comes back', async () => {
  // Owner (2026-11-18): a refused Ремиксы2 → Ремиксы merge left one Ремиксы2 card and lost Ремиксы; the Gallery must
  // show both again at once, without a page reload.
  const trackPath = 'C:\\Music\\ДДТ\\Ремиксы\\04. Храм.mp3';
  const album = { key: 'ддт::ремиксы2', name: 'Ремиксы2', album_artist: 'ДДТ', tracks: [{ path: trackPath, album: 'Ремиксы2' }] };
  const closedModal = { hidden: true };
  let refreshes = 0;
  const context = loadHelper([album], {
    document: { body: { classList: { add() {}, remove() {} } }, getElementById() { return closedModal; } },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() { return { [trackPath]: { album: 'Ремиксы' } }; },
    buildOptimisticUpdatedAlbumsFromEdits() { return [{ ...album, name: 'Ремиксы' }]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return []; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    claimTagEditViewMutation() { return { id: 'refused-merge' }; },
    releaseFailedTagEditViewMutation() {},
    async refreshCurrentViewAfterBackgroundCompletion() { refreshes += 1; return true; },
    async fetch() {
      return { ok: false, status: 500, async json() { return { ok: false, error: 'Library changes are still being reconciled.' }; } };
    },
  });
  context.state.ui = { viewStateRevision: 7 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(refreshes, 1);
});

test('manual tag edit keeps the editor closed after an immediate rolled-back persistence failure', async () => {
  const trackPath = 'C:\\Music\\Axxis\\Black Edition\\01 - Kingdom.mp3';
  const album = {
    key: 'axxis::kingdom::black',
    name: 'Kingdom of the Night II (Black Edition)',
    album_artist: 'Axxis',
    tracks: [{ path: trackPath, album: 'Kingdom of the Night II (Black Edition)' }],
  };
  const values = {
    [trackPath]: {
      album: 'Kingdom of the Night II',
      edition: 'Black Edition',
    },
  };
  const alerts = [];
  const clearedOptimisticSplits = [];
  const optimisticSplit = { taskIds: ['cover-task-1'] };
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: values[trackPath].album, edition: values[trackPath].edition } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    recordCoverLookupOptimisticSplit() { return optimisticSplit; },
    clearCoverLookupOptimisticSplit(split) { clearedOptimisticSplits.push(split); },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    scheduleBrowserAnimationFrame() {},
    async prependUtilityLogHistoryEntry() {},
    async fetch() {
      return {
        ok: false,
        async json() {
          return {
            ok: false,
            error: 'Source changed during the tag edit. Retry with the preserved values.',
            save_task_id: 'failed-tag-save',
            save_task_status: 'failed',
            failure_stage: 'persistence',
            edit_outcome: 'failed_rolled_back',
            log_entry: { id: 'tag-edit-failure-41', action: 'Tag edit failed' },
          };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 7 };
  context.state.tagEditor = { album, tracks: album.tracks, values };
  const originalDraft = context.state.tagEditor;

  await context.confirmManualTagEdit();

  assert.strictEqual(context.state.tagEditor, originalDraft);
  assert.strictEqual(context.state.tagEditor.values, values);
  assert.equal(closedModal.hidden, true);
  assert.equal(
    alerts.at(-1)[0],
    'Source changed during the tag edit. Retry with the preserved values.',
  );
  assert.deepEqual(clearedOptimisticSplits, [optimisticSplit]);

  clearedOptimisticSplits.length = 0;
  context.tagEditViewMutationStillOwnsResources = () => false;
  context.state.tagEditor = { album, tracks: album.tracks, values };
  await context.confirmManualTagEdit();
  assert.deepEqual(clearedOptimisticSplits, [], 'an older failed request cannot undo a newer cover merge');
});

// Owner (2026-11-22): a file that can't be written says so in the owner's words, never with its path or error.
// 2026-12-06: a written file that did not keep a value (the year 200 read back as "0200") is not read-only.
// EDIT-TAGS-MISSING-FILE (owner, 2026-12-07): a file cut before Apply is counted and called missing, not read-only.
for (const [stage, text, extra = {}] of [
  ['media_write', 'Save failed: Read-only files'],
  ['media_verification', 'Save failed: the files could not keep these values'],
  ['persistence', 'Failed to edit tags.'],
  ['media_missing', "Save failed: 1 file's tags couldn't be saved because the file is missing, so no tags were changed.", { failed_file_count: 1 }],
  ['media_missing', "Save failed: 2 files' tags couldn't be saved because the files are missing, so no tags were changed.", { failed_file_count: 2 }],
  ['media_unfinished', 'Tags were not saved. The app could not finish writing 1 file: “First”. Check that it still plays.',
    { edit_outcome: 'recovery_pending', unfinished_tracks: [{ title: 'First', file_name: '01.mp3' }] }],
  ['media_unfinished', 'Tags were not saved. The app could not finish writing 2 files: “First”, “02.mp3”. Check that they still play.',
    { edit_outcome: 'recovery_pending', unfinished_tracks: [{ title: 'First', file_name: '01.mp3' }, { title: '', file_name: '02.mp3' }] }],
]) {
test(`FTC-TAGS-040 manual tag edit keeps the editor closed after a logged ${stage} failure and says why${extra.failed_file_count || extra.unfinished_tracks ? ` (${extra.failed_file_count || extra.unfinished_tracks.length})` : ''}`, async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Track.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album' }],
  };
  const alerts = [];
  const refreshes = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    async refreshCurrentViewAfterBackgroundCompletion(options) { refreshes.push(options); return true; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: 'Failed Rename' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    async prependUtilityLogHistoryEntry() {},
    async fetch() {
      return {
        ok: false,
        async json() {
          return {
            ok: false,
            error: `PermissionError: cannot write ${trackPath}`,
            failure_stage: stage,
            edit_outcome: 'failed_rolled_back',
            log_entry: { id: 'tag-edit-failure-42', action: 'Tag edit failed' },
            ...extra,
          };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 7 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(closedModal.hidden, true);
  assert.equal(alerts.at(-1)[0], text);
  assert.doesNotMatch(JSON.stringify(alerts.at(-1)), /C:\\Music|PermissionError/);
  assert.deepEqual(JSON.parse(JSON.stringify(alerts.at(-1)[3])), {
    logHistoryEntryId: 'tag-edit-failure-42',
    logHistoryLink: true,
  });
  // FAILED-SAVE-GALLERY (owner, 11-29): the restored Gallery is re-read in place, never behind Loading selection.
  assert.deepEqual(JSON.parse(JSON.stringify(refreshes)), [{ preserveScroll: true }]);
});
}

// Owner (2026-11-23), "Name the songs": tracks the library no longer holds are named in the alert by the
// server's text (track titles, never paths); any other refusal keeps the generic message.
for (const [code, expected] of [
  ['tracks_not_in_library', 'These tracks are no longer in the library: Second Song. Reload the album and try again.'],
  ['file_replaced', 'These tracks are no longer in the library: Second Song. Reload the album and try again.'],
  ['some_other_refusal', 'Failed to edit tags.'],
]) {
test(`a save refused with ${code} shows ${expected === 'Failed to edit tags.' ? 'the generic message' : 'the server\'s text'}`, async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\02 - Second Song.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path: trackPath, album: 'Album', title: 'Second Song' }],
  };
  const alerts = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { title: 'Renamed Song' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    async prependUtilityLogHistoryEntry() {},
    async fetch() {
      return {
        ok: false,
        status: 409,
        async json() {
          return {
            ok: false,
            code,
            error: 'These tracks are no longer in the library: Second Song. Reload the album and try again.',
          };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 7 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(alerts.at(-1)[0], expected);
  assert.doesNotMatch(JSON.stringify(alerts.at(-1)), /C:\\\\Music/);
});
}

test('a failed tag edit whose files could not be put back says those files keep the new tags', async () => {
  const trackPath = 'C:\\Music\\ДДТ\\Ремиксы\\01 - Track.flac';
  const album = {
    key: 'ддт::ремиксы::2000',
    name: 'Ремиксы',
    album_artist: 'ДДТ',
    tracks: [{ path: trackPath, album: 'Ремиксы' }],
  };
  const alerts = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() {
      return { [trackPath]: { album: 'Ремиксы 2' } };
    },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    async prependUtilityLogHistoryEntry() {},
    async fetch() {
      return {
        ok: false,
        async json() {
          return {
            ok: false,
            error: `Structural tag edit database commit failed and media compensation also failed: ${trackPath}: file is in use`,
            save_task_id: 'failed-tag-save',
            save_task_status: 'failed',
            failure_stage: 'persistence',
            edit_outcome: 'recovery_pending',
            log_entry: { id: 'tag-edit-failure-43', action: 'Tag edit failed' },
          };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 7 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(
    alerts.at(-1)[0],
    'Tags were not saved, and some files could not be put back. Those files keep the new tags; the Gallery shows them after the next library scan.',
  );
  assert.doesNotMatch(alerts.at(-1)[0], /C:\Music/);
});

for (const [name, fetchResult] of [
  ['the connection drops', () => Promise.reject(new TypeError('Failed to fetch'))],
  ['a proxy answers instead of the server', () => Promise.resolve({ ok: false, json: async () => { throw new SyntaxError('not JSON'); } })],
]) {
  test(`a tag save whose answer is lost when ${name} reloads instead of reporting failure`, async () => {
    const trackPath = 'C:\Music\Artist\Album\01 - Track.flac';
    const album = { key: 'artist::album::2000', name: 'Album', album_artist: 'Artist', tracks: [{ path: trackPath, album: 'Album' }] };
    const alerts = [];
    const restored = [];
    let refreshes = 0;
    const closedModal = { hidden: true };
    const context = loadHelper([album], {
      document: { body: { classList: { add() {}, remove() {} } }, getElementById() { return closedModal; } },
      getTagEditConfirmElements() { return { overlay: closedModal }; },
      getTagEditorElements() { return { overlay: closedModal }; },
      buildChangedTagEditorUpdates() { return { [trackPath]: { album: 'Renamed' } }; },
      buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
      deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
      applyUpdatedAlbumsToCurrentView(albums, options) { if (options?.tagEdits?.[trackPath]?.album === 'Album') restored.push(albums); return albums; },
      updateOpenTrackModalAfterTagEdit() {},
      renderView() {},
      showRepairAlert(...args) { alerts.push(args); },
      async prependUtilityLogHistoryEntry() {},
      async refreshCurrentViewAfterBackgroundCompletion() { refreshes += 1; return true; },
      fetch: fetchResult,
    });
    context.state.ui = { viewStateRevision: 7 };
    context.state.tagEditor = { album, tracks: album.tracks, values: {} };

    await context.confirmManualTagEdit();

    assert.match(alerts.at(-1)[0], /may already be saved/);
    assert.equal(refreshes, 1);
    assert.deepEqual(restored, []);
  });
}

test('a tag save whose answer is lost keeps the edit and waits in the Edit Queue instead of reloading', async () => {
  // Owner (2026-11-17): no answer is not a failure; the save is sent again later under the same id.
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Track.flac';
  const album = { key: 'artist::album::2000', name: 'Album', album_artist: 'Artist', tracks: [{ path: trackPath, album: 'Album' }] };
  const alerts = [];
  const restored = [];
  const queued = [];
  const posted = [];
  let refreshes = 0;
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    window: { AlbumHavenPendingTagEdits: { add: (entry) => queued.push(entry) } },
    crypto: { randomUUID: () => '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b' },
    document: { body: { classList: { add() {}, remove() {} } }, getElementById() { return closedModal; } },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() { return { [trackPath]: { album: 'Renamed' } }; },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView(albums, options) { if (options?.tagEdits?.[trackPath]?.album === 'Album') restored.push(albums); return albums; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert(...args) { alerts.push(args); },
    showToast() {},
    async prependUtilityLogHistoryEntry() {},
    async refreshCurrentViewAfterBackgroundCompletion() { refreshes += 1; return true; },
    // The pause between the health checks that confirm the network failure keeps the test alive; the
    // later reachability probes do not keep the process running.
    setTimeout: (callback, delay) => {
      const timer = setTimeout(callback, delay);
      if (delay !== 750) timer.unref();
      return timer;
    },
    fetch(url, options) {
      if (url !== '/health') posted.push(JSON.parse(options.body));
      return Promise.reject(new TypeError('Failed to fetch'));
    },
  });
  context.state.ui = { viewStateRevision: 7 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(posted[0].client_request_id, '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b');
  assert.equal(queued.length, 1);
  assert.equal(queued[0].id, '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b');
  assert.equal(JSON.stringify(queued[0].payload), JSON.stringify(posted[0]), 'the queued save is exactly what was sent');
  assert.equal(refreshes, 0, 'the edit is not replaced by a reload from before the save');
  assert.deepEqual(restored, [], 'the edit is never rolled back');
  assert.equal(alerts.length, 1, 'only the "Saving tags" notice was shown');
});

// Owner (2026-12-05), of "Couldn't reach the server" while the server answered slowly: "why? the
// server is right there working". Only a network failure that health checks confirm says so; a slow
// or verdict-less answer is a save still in progress. Either way the edit waits in the Edit Queue.
// Owner (2026-12-06): the device without a network says it is offline, not that the server is.
for (const [name, respond, serverUnreachable, expected, onLine = true] of [
  ['a network failure the health checks confirm', () => Promise.reject(new TypeError('Failed to fetch')), true, /^Couldn’t reach the server\. Your tag edit is kept and will be sent when it answers\.$/],
  ['the device offline', () => Promise.reject(new TypeError('Failed to fetch')), true, /^You’re offline\. Your tag edit is kept and will be sent when you reconnect\.$/, false],
  ['a lost connection to a server that still answers its health check', () => Promise.reject(new TypeError('Failed to fetch')), false, /Still saving/],
  ['a gateway timeout from a busy server', async () => ({ ok: false, status: 504, async json() { throw new SyntaxError('not JSON'); } }), true, /Still saving/],
  ['the server’s own 500 without a verdict', async () => ({ ok: false, status: 500, async json() { return { error: 'busy' }; } }), true, /Still saving/],
]) {
  test(`a tag save with ${name} is queued, and says ${expected.source}`, async () => {
    const trackPath = 'C:\Music\Artist\Album\01 - Track.flac';
    const album = { key: 'artist::album::2000', name: 'Album', album_artist: 'Artist', tracks: [{ path: trackPath, album: 'Album' }] };
    const toasts = [];
    const queued = [];
    let checks = 0;
    const closedModal = { hidden: true };
    const context = loadHelper([album], {
      window: { AlbumHavenPendingTagEdits: { add: (entry) => queued.push(entry) } },
      crypto: { randomUUID: () => '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b' },
      document: { body: { classList: { add() {}, remove() {} } }, getElementById() { return closedModal; } },
      getTagEditConfirmElements() { return { overlay: closedModal }; },
      getTagEditorElements() { return { overlay: closedModal }; },
      buildChangedTagEditorUpdates() { return { [trackPath]: { album: 'Renamed' } }; },
      buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
      deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
      applyUpdatedAlbumsToCurrentView(albums) { return albums; },
      updateOpenTrackModalAfterTagEdit() {},
      renderView() {},
      showRepairAlert() {},
      showToast(...args) { toasts.push(args); },
      async prependUtilityLogHistoryEntry() {},
      async refreshCurrentViewAfterBackgroundCompletion() { return true; },
      fetch: respond,
      navigator: { onLine },
    });
    context.confirmServerUnreachable = async () => { checks += 1; return serverUnreachable; };
    context.state.ui = { viewStateRevision: 7 };
    context.state.tagEditor = { album, tracks: album.tracks, values: {} };

    await context.confirmManualTagEdit();

    assert.equal(queued.length, 1, 'the edit waits in the Edit Queue');
    assert.equal(toasts.length, 1);
    assert.match(toasts[0][0], expected);
    assert.equal(checks, respond.toString().includes('TypeError') ? 1 : 0, 'only a network failure is checked');
  });
}

test('repair POST does not apply origin albums after navigation and passes its revision to the save task', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Selected.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    tracks: [{ path: trackPath, album: 'Album' }],
  };
  const updatedAlbum = { ...album, name: 'Repaired Album' };
  const localMutations = [];
  const watchedTasks = [];
  const context = loadHelper([album], {
    getSelectedProblematicAlbum() { return album; },
    getSelectedRepairRowKeys() { return [`${trackPath}::album`]; },
    getIgnoredRepairRowKeys() { return []; },
    getSelectedSeparateReleaseKeys() { return []; },
    showRepairProgressOverlay() {},
    hideRepairProgressOverlay() {},
    closeRepairConfirmModal() {},
    applyUpdatedAlbumsToCurrentView(...args) { localMutations.push(['apply', ...args]); },
    updateOpenTrackModalAfterTagEdit(...args) { localMutations.push(['modal', ...args]); },
    showRepairAlert() {},
    watchSaveTask(...args) { watchedTasks.push(args); },
    async fetch() {
      return {
        ok: true,
        async json() {
          context.state.ui.viewStateRevision = 42;
          return {
            ok: true,
            changed_count: 1,
            updated_albums: [updatedAlbum],
            save_task_id: 'repair-save-task-after-navigation',
          };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 41 };
  context.state.utility = {
    pendingRepairKey: album.key,
    pendingRepairAction: 'repair',
    problematicFiles: [album],
  };

  await context.confirmRepairSelectedAlbum();

  assert.deepEqual(localMutations, []);
  assert.equal(watchedTasks.length, 1);
  assert.equal(watchedTasks[0][0], 'repair-save-task-after-navigation');
  assert.equal(watchedTasks[0][1].originatingViewStateRevision, 41);
});

test('problem exclusion delegates to the optimistic queue without opening tag-repair progress', async () => {
  const ignoredRowKey = 'album::problem-album::missing-cover-art';
  const album = {
    key: 'album',
    name: 'Album',
    album_artist: 'Artist',
    year: 2005,
    album_problem_rows: [{
      row_key: ignoredRowKey,
      reason: 'Missing cover art',
    }],
    tracks: [],
  };
  const queued = [];
  let progressOverlayCalls = 0;
  let repairFetchCalls = 0;
  const context = loadHelper([album], {
    getSelectedProblematicAlbum() { return album; },
    getSelectedRepairRowKeys() { return []; },
    getIgnoredRepairRowKeys() { return [ignoredRowKey]; },
    getSelectedSeparateReleaseKeys() { return []; },
    showRepairProgressOverlay() { progressOverlayCalls += 1; },
    hideRepairProgressOverlay() {},
    queueProblemExclusionCreate(input) {
      queued.push(input);
      return Promise.resolve();
    },
    fetch() { repairFetchCalls += 1; },
  });
  context.state.ui = { viewStateRevision: 1 };
  context.state.utility = {
    pendingRepairKey: album.key,
    pendingRepairAction: 'detected',
    problematicFiles: [album],
    rulesLoaded: true,
    rules: [{ key: 'problem-ignores', count: 0, album_items: [], file_items: [] }],
  };

  await context.confirmRepairSelectedAlbum();

  assert.equal(queued.length, 1);
  assert.strictEqual(queued[0].album, album);
  assert.deepEqual(
    Array.from(queued[0].items, (item) => ({
      row_key: item.row_key,
      scope: item.scope,
      album_key: item.album_key,
    })),
    [{ row_key: ignoredRowKey, scope: 'album', album_key: album.key }],
  );
  assert.equal(progressOverlayCalls, 0);
  assert.equal(repairFetchCalls, 0, 'an exclusion must not call /utilities/repair-album');
});

test('separate releases submits only its keys when problem exclusions are also selected', async () => {
  const album = { key: 'album', name: 'Album', tracks: [{ path: 'C:\\Music\\01.flac' }] };
  let requestPayload = null;
  const context = loadHelper([album], {
    getSelectedProblematicAlbum() { return album; },
    getSelectedRepairRowKeys() { return []; },
    getIgnoredRepairRowKeys() { return ['album::problem-album::missing-cover-art']; },
    getSelectedSeparateReleaseKeys() { return ['artist::album']; },
    showRepairProgressOverlay() {},
    hideRepairProgressOverlay() {},
    closeRepairConfirmModal() {},
    applyUpdatedAlbumsToCurrentView() { return []; },
    updateOpenTrackModalAfterTagEdit() {},
    showRepairAlert() {},
    showToast() {},
    applyRepairResultToProblematicFiles() {},
    async fetch(_url, options) {
      requestPayload = JSON.parse(options.body);
      return {
        ok: true,
        async json() {
          return { ok: true, changed_count: 0, updated_albums: [] };
        },
      };
    },
  });
  context.state.ui = { viewStateRevision: 1 };
  context.state.utility = {
    pendingRepairKey: album.key,
    pendingRepairAction: 'separate-release',
    problematicFiles: [album],
    rulesLoaded: false,
  };

  await context.confirmRepairSelectedAlbum();

  assert.deepEqual(requestPayload.ignored_rows, []);
  assert.deepEqual(requestPayload.separate_release_keys, ['artist::album']);
});

class TrackModalTestClassList {
  constructor() {
    this.values = new Set();
  }

  add(...tokens) {
    tokens.forEach((token) => this.values.add(String(token)));
  }

  remove(...tokens) {
    tokens.forEach((token) => this.values.delete(String(token)));
  }

  contains(token) {
    return this.values.has(String(token));
  }
}

class TrackModalTestElement {
  constructor(tagName = 'div') {
    this.tagName = String(tagName).toUpperCase();
    this.attributes = new Map();
    this.classList = new TrackModalTestClassList();
    this.dataset = {};
    this.hidden = false;
    this.textContent = '';
    this.parentElement = null;
    this.children = [];
    this._innerHTML = '';
    this._slot = null;
    this._image = null;
    this.isConnected = true;
  }

  get innerHTML() {
    return this._innerHTML;
  }

  set innerHTML(value) {
    const disconnect = (node) => {
      if (!(node instanceof TrackModalTestElement)) return;
      node.isConnected = false;
      node.children.forEach(disconnect);
    };
    this.children.forEach(disconnect);
    this._innerHTML = String(value);
    this.children = [];
    this._slot = null;
    this._image = null;
    if (this._innerHTML.includes('track-modal-cover-image-slot')) {
      const slot = new TrackModalTestElement('span');
      slot.parentElement = this;
      slot._replaceOwner = this;
      slot.isConnected = this.isConnected;
      slot.classList.add('track-modal-cover-image-slot');
      this._slot = slot;
      this.children.push(slot);
    } else if (this._innerHTML.includes('track-modal-cover-visual')) {
      const slot = new TrackModalTestElement('span');
      slot.parentElement = this;
      slot.outerHTML = this._innerHTML;
    }
  }

  set outerHTML(value) {
    const owner = this._replaceOwner || this.parentElement;
    if (!(owner instanceof TrackModalTestElement)) return;
    const markup = String(value);
    owner._innerHTML = owner._innerHTML.replace(
      /<span class="track-modal-cover-image-slot"><\/span>/,
      markup,
    );
    const visual = new TrackModalTestElement('span');
    visual.classList.add('track-modal-cover-visual');
    if (/class="[^"]*\bis-loading\b/.test(markup)) visual.classList.add('is-loading');
    visual.parentElement = owner;
    visual.isConnected = owner.isConnected;
    const image = new TrackModalTestImage();
    image.parentElement = visual;
    image.isConnected = visual.isConnected;
    const imageMarkup = markup.match(/<img\b[\s\S]*?>/i)?.[0] || '';
    for (const match of imageMarkup.matchAll(/([:\w-]+)="([^"]*)"/g)) {
      image.setAttribute(match[1], match[2]);
    }
    visual.children = [image];
    visual._image = image;
    owner.children = [visual];
    owner._slot = null;
    owner._image = image;
  }

  getAttribute(name) {
    return this.attributes.get(String(name)) || '';
  }

  setAttribute(name, value) {
    this.attributes.set(String(name), String(value));
  }

  removeAttribute(name) {
    this.attributes.delete(String(name));
  }

  appendChild(child) {
    child.parentElement = this;
    child.isConnected = this.isConnected;
    this.children.push(child);
    if (child instanceof TrackModalTestImage) this._image = child;
    return child;
  }

  replaceWith(replacement) {
    const owner = this._replaceOwner || this.parentElement;
    if (!(owner instanceof TrackModalTestElement)) return;
    const setConnected = (node, connected) => {
      node.isConnected = connected;
      node.children.forEach(child => setConnected(child, connected));
    };
    setConnected(this, false);
    replacement.parentElement = owner;
    setConnected(replacement, owner.isConnected);
    owner.children = [replacement];
    owner._slot = null;
    owner._image = replacement instanceof TrackModalTestImage
      ? replacement
      : replacement.querySelector('img');
  }

  querySelector(selector) {
    const query = String(selector);
    if (query === '.track-modal-cover-image-slot') return this._slot;
    if (query === 'img' || query.startsWith('img[') || query === '.track-modal-cover-visual img') {
      return this._image;
    }
    for (const child of this.children) {
      const match = child.querySelector(query);
      if (match) return match;
    }
    return null;
  }

  closest(selector) {
    if (String(selector) === '.track-modal-cover-visual' && this.classList.contains('track-modal-cover-visual')) {
      return this;
    }
    return this.parentElement?.closest(selector) || null;
  }
}

class TrackModalTestImage extends TrackModalTestElement {
  constructor() {
    super('img');
    this.complete = false;
    this.naturalWidth = 0;
    this.currentSrc = '';
  }

  setAttribute(name, value) {
    super.setAttribute(name, value);
    if (String(name) === 'src') this.currentSrc = String(value);
  }

  removeAttribute(name) {
    super.removeAttribute(name);
    if (String(name) === 'src') this.currentSrc = '';
  }
}

function createDeferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function createTrackModalCoverContext(options = {}) {
  const albums = options.albums || [{
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    cover_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\cover.png',
    tracks: [],
  }];
  const cover = new TrackModalTestElement('div');
  const elements = {
    overlay: new TrackModalTestElement('div'),
    cover,
    header: new TrackModalTestElement('div'),
    title: new TrackModalTestElement('h2'),
    subtitle: new TrackModalTestElement('div'),
    list: new TrackModalTestElement('div'),
    footer: new TrackModalTestElement('div'),
    tabs: new TrackModalTestElement('div'),
    missingWarning: new TrackModalTestElement('div'),
    duplicateWarning: new TrackModalTestElement('div'),
    duplicateTabs: new TrackModalTestElement('div'),
    folder: new TrackModalTestElement('button'),
    editTags: new TrackModalTestElement('button'),
  };
  const loaderCalls = [];
  const directFetchCalls = [];
  const documentBody = new TrackModalTestElement('body');
  const context = {
    ButtonComponent,
    console,
    Promise,
    URL,
    window: { location: { href: 'http://127.0.0.1:4173/' } },
    HTMLElement: TrackModalTestElement,
    HTMLImageElement: TrackModalTestImage,
    document: {
      body: documentBody,
      images: [],
      createElement(tagName) {
        return String(tagName).toLowerCase() === 'img'
          ? new TrackModalTestImage()
          : new TrackModalTestElement(tagName);
      },
      getElementById() {
        return null;
      },
      querySelectorAll() {
        return [];
      },
    },
    state: {
      player: { current: null },
      modalReleases: albums,
      modalReleaseIndex: 0,
      modalDuplicateSourceIndices: {},
      ui: {},
      view: {
        artist_groups: [{ artist: 'Artist Alpha', albums }],
        primary_artist_groups: [],
        family_artist_groups: [],
        ignored_version_keys: [],
        manual_version_links: {},
      },
    },
    getTrackModalElements() {
      return elements;
    },
    getAlbumRequestKey(album) {
      return String(album?.key || '');
    },
    getAlbumIdentity(album) {
      return String(album?.key || '');
    },
    escapeHtml(value) {
      return String(value);
    },
    albumHasDisplayCover() {
      return true;
    },
    buildAlbumDisplayCoverUrl(album) {
      return `/cover/${encodeURIComponent(album.cover_ref)}?size=480&v=fixture`;
    },
    buildAlbumLightboxCoverUrl(album) {
      return `/cover/${encodeURIComponent(album.cover_ref)}?v=fixture`;
    },
    async loadGalleryCoverPreviewImage(image, productionUrl, loaderOptions = {}) {
      loaderCalls.push({ image, productionUrl, options: loaderOptions });
      image.setAttribute('data-production-cover-src', productionUrl);
      const result = await options.resolvePreview(productionUrl);
      if (typeof loaderOptions.isCurrent === 'function' && !loaderOptions.isCurrent()) return null;
      if (result?.displayUrl) image.setAttribute('src', result.displayUrl);
      return result;
    },
    fetch(...args) {
      directFetchCalls.push(args);
      throw new Error('the track modal must not fetch a production cover outside the shared gallery loader');
    },
    formatAlbumDuration() {
      return '';
    },
    getPlayerPlaybackSnapshot() {
      return { paused: true, ended: false, currentTime: 0, duration: 0 };
    },
    formatTrackDuration() {
      return '0:00';
    },
    formatLoopTime() {
      return '0:00';
    },
    getProblematicAlbumForTrackPath() {
      return null;
    },
    refreshTrackModalPlaybackState() {},
  };
  vm.createContext(context);
  albumUiComponentSources.forEach(({ filename, source }) => {
    vm.runInContext(source, context, { filename });
  });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, cover, elements, loaderCalls, directFetchCalls };
}

async function flushTrackModalCoverWork() {
  await Promise.resolve();
  await Promise.resolve();
}

test('track-modal selected covers reuse the artbox and expose no source paths', () => {
  const album = {
    key: 'ordered-cover-album',
    name: 'Ordered Cover Album',
    album_artist: 'Artist',
    cover_path: 'C:/private/front.jpg',
    tracks: [],
    selected_covers_loaded: true,
    selected_covers: [
      { selection_id: 'front', image_url: '/cover?selection_id=front' },
      { selection_id: 'back', image_url: '/cover?selection_id=back' },
      { selection_id: 'insert', unavailable: true },
    ],
  };
  const { context, cover } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:selected-cover', cached: true }),
  });

  context.renderTrackModalRelease(album);

  assert.match(cover.innerHTML, /album-details-cover-stack/);
  assert.match(cover.innerHTML, /album-artbox/);
  assert.match(cover.innerHTML, /data-selected-cover-index="0"/);
  assert.match(cover.innerHTML, /data-album-details-cover-index="1"/);
  assert.match(cover.innerHTML, /selection_id=back/);
  assert.doesNotMatch(cover.innerHTML, /C:\/private|data-cover-path/);

  context.state.ui.trackModalSelectedCoverBrowser = { albumKey: album.key, index: 1 };
  context.renderTrackModalRelease(album);
  assert.match(cover.innerHTML, /data-selected-cover-index="1"/);
  assert.match(cover.innerHTML, /data-cover-src="\/cover\?selection_id=back"/);

  context.state.ui.trackModalSelectedCoverBrowser = { albumKey: album.key, index: 2 };
  context.renderTrackModalRelease(album);
  assert.match(cover.innerHTML, /Selected cover 3 for Ordered Cover Album is unavailable/);
  assert.match(cover.innerHTML, /album-artbox--missing/);
  assert.doesNotMatch(cover.innerHTML, /data-selected-cover-index="[01]"/);
});

// FTC-COVERS-067: after a save, the album's details load again and name a selected cover by another address (the
// saved preview instead of the Cover Look Up picture). The front keeps the decoded picture of the same selected cover
// and loads nothing: loading the new address showed the same cover fetched again in the middle of a shuffle.
test('a front cover drawn again for the same selected cover keeps its picture whatever its new address', async () => {
  const album = {
    key: 'ordered-cover-album',
    name: 'Ordered Cover Album',
    album_artist: 'Ordered Artist',
    cover_ref: 'front-ref',
    tracks: [],
    selected_covers_loaded: true,
    selected_covers: [
      { selection_id: 'front', image_url: '/cover?selection_id=front' },
      { selection_id: 'back', image_url: '/cover/lookup-back?v=1' },
    ],
  };
  const { context, cover, loaderCalls } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:back', cached: true }),
  });
  context.state.ui.trackModalSelectedCoverBrowser = { albumKey: album.key, index: 1 };
  context.renderTrackModalRelease(album);
  await flushTrackModalCoverWork();
  const shown = cover.querySelector('.track-modal-cover-visual img');
  shown.complete = true;
  shown.naturalWidth = 480;
  shown.setAttribute('data-cover-visual-state', 'ready');
  assert.equal(loaderCalls.length, 1);

  album.selected_covers[1] = { selection_id: 'back', image_url: '/cover?selection_id=back' };
  context.renderTrackModalRelease(album);
  await flushTrackModalCoverWork();

  assert.equal(cover.querySelector('.track-modal-cover-visual img'), shown, 'the front keeps its decoded picture');
  assert.deepEqual(loaderCalls.slice(1).map((call) => call.productionUrl), [], 'nothing loads again');
});

test('first track-modal cover render stays source-less until a shared-cache hit resolves', async () => {
  const cachedResult = createDeferred();
  const { context, cover, loaderCalls, directFetchCalls } = createTrackModalCoverContext({
    resolvePreview: () => cachedResult.promise,
  });

  context.renderTrackModalRelease(context.state.modalReleases[0]);

  const image = cover.querySelector('img');
  assert.ok(image instanceof TrackModalTestImage);
  assert.equal(image.getAttribute('src'), '', 'first render must not assign the production cover URL directly');
  assert.equal(loaderCalls.length, 1, 'the modal must resolve its preview through the shared gallery loader');
  assert.match(loaderCalls[0].productionUrl, /^\/cover\/.*size=480/);
  assert.equal(typeof loaderCalls[0].options.isCurrent, 'function');
  assert.equal(loaderCalls[0].options.isCurrent(), true);
  assert.deepEqual(directFetchCalls, []);

  cachedResult.resolve({ displayUrl: 'blob:gallery-cache-hit', cached: true });
  await flushTrackModalCoverWork();

  assert.equal(image.getAttribute('src'), 'blob:gallery-cache-hit');
  assert.deepEqual(directFetchCalls, [], 'a cache hit must add no production fetch path');
});

test('track-modal cover exposes gallery navigation only for gallery-enabled modal opens', () => {
  const singleCover = createTrackModalCoverContext({
    resolvePreview: async () => ({ displayUrl: 'blob:single-cover', cached: true }),
  });
  singleCover.context.state.ui.trackModalCoverLightboxGallery = false;
  singleCover.context.renderTrackModalRelease(singleCover.context.state.modalReleases[0]);
  assert.doesNotMatch(singleCover.cover.innerHTML, /data-lightbox-gallery="visible"/);

  const galleryEnabled = createTrackModalCoverContext({
    resolvePreview: async () => ({ displayUrl: 'blob:gallery-cover', cached: true }),
  });
  galleryEnabled.context.state.ui.trackModalCoverLightboxGallery = true;
  galleryEnabled.context.renderTrackModalRelease(galleryEnabled.context.state.modalReleases[0]);
  assert.match(galleryEnabled.cover.innerHTML, /data-lightbox-gallery="visible"/);
});

test('missing album details lead with the warning and expose only the authorized removal action', () => {
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    album_artist: 'Transatlantic',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
    allowed_actions: { 'library.inventory.manage': true },
    tracks: [],
  };
  const { context, elements, cover } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: '', cached: false }),
  });

  context.renderTrackModalRelease(album);

  assert.ok(
    primaryModalsTemplate.indexOf('id="track-modal-missing-warning"')
      < primaryModalsTemplate.indexOf('id="track-modal-list"'),
    'the missing warning must precede the track table in Album Details',
  );
  assert.equal(elements.missingWarning.hidden, false);
  assert.match(
    elements.missingWarning.innerHTML,
    /This album cannot be found under the current libraries\. Its library entry is still saved\./,
  );
  assert.match(elements.missingWarning.innerHTML, /data-remove-missing-album="1"/);
  assert.match(elements.missingWarning.innerHTML, />Remove from library</);
  assert.doesNotMatch(elements.missingWarning.innerHTML, />Keep</);
  assert.equal(elements.folder.hidden, false);
  assert.equal(elements.editTags.hidden, false);
  assert.doesNotMatch(
    cover.innerHTML,
    /data-open-lightbox|data-open-track-modal-cover-lookup|data-track-modal-fast-cover-fetch/,
  );
  assert.doesNotMatch(elements.list.innerHTML, /play-track-button|data-track-row-path/);
});

test('missing album details tell read-only reviewers to ask an owner or administrator', () => {
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    album_artist: 'Transatlantic',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
    allowed_actions: { 'library.inventory.manage': false },
    tracks: [],
  };
  const { context, elements } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: '', cached: false }),
  });

  context.renderTrackModalRelease(album);

  assert.match(
    elements.missingWarning.innerHTML,
    /Ask an owner or administrator to remove it\./,
  );
  assert.doesNotMatch(elements.missingWarning.innerHTML, /data-remove-missing-album/);
});

test('missing album removal confirmation uses the approved destructive copy', () => {
  const context = loadHelper([]);

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.buildMissingAlbumRemovalConfirmation({
      name: 'SMPTe - The Roine Stolt Mixes',
    }))),
    {
      title: 'Remove album?',
      message: 'Remove “SMPTe - The Roine Stolt Mixes” from Album Haven? Its local files are already missing. This removes the album and its Album Haven data. It does not delete files from disk.',
      cancelLabel: 'Cancel',
      acceptLabel: 'Remove album',
      danger: true,
    },
  );
});

test('confirmed missing album removal drops the card and preserves authoritative sidebar membership until refresh', () => {
  const missingAlbum = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    album_artist: 'Transatlantic',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
  };
  const survivingAlbum = {
    key: 'king-crimson-red',
    name: 'Red',
    album_artist: 'King Crimson',
  };
  const renders = [];
  const context = loadHelper([], {
    state: {
      view: {
        artist_groups: [{ artist: 'Transatlantic', albums: [missingAlbum] }, { artist: 'King Crimson', albums: [survivingAlbum] }],
        primary_artist_groups: [{ artist: 'Transatlantic', albums: [missingAlbum] }],
        family_artist_groups: [{ artist: 'King Crimson', albums: [survivingAlbum] }],
        artists_sidebar: [{ artist: 'Transatlantic', count: 1 }, { artist: 'King Crimson', count: 1 }],
        artist_count: 2,
        album_count: 2,
      },
      gallery: { albumIndex: new Map([[missingAlbum.key, missingAlbum], [survivingAlbum.key, survivingAlbum]]) },
      utility: {
        problematicFiles: [missingAlbum],
        selectedProblematicKey: missingAlbum.key,
      },
    },
    renderView(options) {
      renders.push(options);
    },
    rebuildAlbumIndex(groups) {
      context.state.gallery.albumIndex = new Map(
        groups.flatMap((group) => group.albums).map((album) => [album.key, album]),
      );
    },
  });

  context.applyMissingAlbumRemovalToView(missingAlbum.key, {
    album_count: 1,
    artist_count: 1,
  });

  assert.deepEqual(
    Array.from(context.state.view.artist_groups, (group) => group.artist),
    ['King Crimson'],
  );
  assert.deepEqual(Array.from(context.state.view.primary_artist_groups), []);
  assert.deepEqual(
    Array.from(context.state.view.family_artist_groups, (group) => group.artist),
    ['King Crimson'],
  );
  assert.deepEqual(
    Array.from(context.state.view.artists_sidebar, (artist) => artist.artist),
    ['Transatlantic', 'King Crimson'],
  );
  assert.equal(context.state.view.album_count, 1);
  assert.equal(context.state.view.artist_count, 1);
  assert.equal(context.state.gallery.albumIndex.has(missingAlbum.key), false);
  assert.deepEqual(Array.from(context.state.utility.problematicFiles), []);
  assert.equal(context.state.utility.selectedProblematicKey, '');
  assert.deepEqual(JSON.parse(JSON.stringify(renders)), [{ preserveScroll: true }]);
});

for (const [name, libraryAlbumCount, mountedAlbumCount] of [
  ['filtered one of many', 7, 1], ['multiple mounted', 3, 3], ['last album', 1, 1],
]) {
  test(`confirmed missing removal reconciles ${name} sidebar membership from the server`, async () => {
    const album = { key: 'missing', name: 'Missing', album_artist: 'Owner', inventory_status: 'missing', allowed_actions: { 'library.inventory.manage': true } };
    const mounted = [album, ...Array.from({ length: mountedAlbumCount - 1 }, (_, index) => ({ key: `other-${index}`, album_artist: 'Owner' }))];
    const sidebar = [{ artist: 'Owner', count: libraryAlbumCount }];
    const canonicalSidebar = libraryAlbumCount > 1 ? [{ artist: 'Owner', count: libraryAlbumCount - 1 }] : [];
    let refreshes = 0;
    const context = loadHelper(mounted, {
      state: { view: { selected_artist: 'Owner', artist_groups: [{ artist: 'Owner', albums: mounted }], artists_sidebar: sidebar, album_count: libraryAlbumCount, artist_count: 1 }, ui: {} },
      async showAppConfirmDialog() { return true; },
      async fetch() { return { ok: true, status: 200, json: async () => ({ removed_album_key: 'missing', library_revision: 9 }) }; },
      buildUrl: () => '/?artist=Owner',
      async fetchAndRender() {
        refreshes += 1;
        assert.deepEqual(Array.from(context.state.view.artists_sidebar), sidebar, 'a filtered gallery cannot decide whole-library membership');
        context.state.view.artists_sidebar = canonicalSidebar;
        context.state.view.album_count = libraryAlbumCount - 1;
        context.state.view.artist_count = canonicalSidebar.length;
        return true;
      },
      closeTrackModal() {}, async loadProblematicFiles() {}, showToast() {}, renderView() {},
    });
    assert.equal(await context.confirmMissingAlbumRemoval(album), true);
    assert.equal(refreshes, 1);
    assert.deepEqual(Array.from(context.state.view.artists_sidebar), canonicalSidebar);
    assert.equal(context.state.view.album_count, libraryAlbumCount - 1);
    assert.equal(context.state.view.artist_count, canonicalSidebar.length);
  });
}

for (const queued of [false, true]) {
test(`confirmed removal fences old view responses and restarts the latest ${queued ? 'queued' : 'active'} navigation target`, async () => {
  const album = { key: 'missing', name: 'Missing', album_artist: 'Owner', inventory_status: 'missing', allowed_actions: { 'library.inventory.manage': true } };
  let resolveRemoval;
  const refreshes = [];
  let aborts = 0;
  const context = loadHelper([album], {
    state: { view: { selected_artist: 'Owner', artist_groups: [{ artist: 'Owner', albums: [album] }], artists_sidebar: [{ artist: 'Owner', count: 3 }], album_count: 3 },
      ui: { viewStateRevision: 4, activeViewRequestId: 8, activeViewRequestUrl: '/view-data?artist=Later', activeViewRequestPush: true, activeViewRequestController: { abort() { aborts += 1; } } }, busy: true },
    async showAppConfirmDialog() { return true; },
    fetch: () => new Promise(resolve => { resolveRemoval = resolve; }),
    buildUrl: view => `/?artist=${view.selected_artist}`,
    closeTrackModal() {}, async loadProblematicFiles() {}, showToast() {}, renderView() {},
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'gallery-refresh-and-status.js'), 'utf8'), context);
  context.renderView = () => {};
  context.fetchAndRender = async (url, push, options) => {
    assert.equal(context.state.view.artist_groups.length, 0, 'the removed card disappears before canonical refresh');
    refreshes.push({ url, push, options });
    context.state.view = { selected_artist: 'Later', artist_groups: [], artists_sidebar: [{ artist: 'Owner', count: 2 }], album_count: 2 };
    return true;
  };
  const removing = context.confirmMissingAlbumRemoval(album);
  await new Promise(resolve => setImmediate(resolve));
  if (queued) context.state.ui.pendingViewRequest = { url: '/?artist=Later', push: true, options: { preserveScroll: false } };
  resolveRemoval({ ok: true, status: 200, json: async () => ({ removed_album_key: 'missing', library_revision: 9 }) });
  assert.equal(await removing, true);
  if (context.requestOwnsCurrentViewState(8, 4)) {
    context.state.view = { selected_artist: 'Owner', artist_groups: [{ artist: 'Owner', albums: [album] }], album_count: 3 };
  }
  assert.equal(context.state.view.selected_artist, 'Later');
  assert.equal(context.state.view.album_count, 2);
  assert.equal(aborts, 1);
  assert.equal(refreshes.length, 1);
  assert.equal(refreshes[0].url, queued ? '/?artist=Later' : '/view-data?artist=Later');
  assert.equal(refreshes[0].push, true);
  assert.equal(refreshes[0].options.preserveScroll, !queued);
  assert.equal(refreshes[0].options.restartIfSameUrl, true);
  // A later user navigation still becomes the current owner normally.
  context.claimLocalViewStateNavigation();
  context.state.ui.activeViewRequestId = 9;
  assert.equal(context.requestOwnsCurrentViewState(9, context.readViewStateRevision()), true);
});
}

for (const queued of [false, true]) {
  test(`removal conflict preserves the latest ${queued ? 'queued' : 'active'} navigation`, async () => {
    const album = { key: 'missing', inventory_status: 'missing', allowed_actions: { 'library.inventory.manage': true } };
    let resolveRemoval;
    const refreshes = [];
    let aborts = 0;
    const context = loadHelper([album], {
      state: { view: { selected_artist: 'Owner', artist_groups: [{ artist: 'Owner', albums: [album] }] },
        ui: { viewStateRevision: 4, activeViewRequestId: 8, activeViewRequestUrl: '/view-data?artist=Later',
          activeViewRequestPush: true, activeViewRequestController: { abort() { aborts += 1; } } }, busy: true },
      showAppConfirmDialog: async () => true,
      fetch: () => new Promise(resolve => { resolveRemoval = resolve; }),
      buildUrl: view => `/?artist=${view.selected_artist}`,
      loadProblematicFiles: async () => {}, showToast() {},
    });
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'gallery-refresh-and-status.js'), 'utf8'), context);
    context.fetchAndRender = async (url, push, options) => {
      assert.equal(context.state.view.artist_groups[0].albums[0], album, 'conflict must retain the card');
      refreshes.push({ url, push, options });
      context.state.view.selected_artist = 'Later';
    };
    const removing = context.confirmMissingAlbumRemoval(album);
    await new Promise(resolve => setImmediate(resolve));
    if (queued) context.state.ui.pendingViewRequest = { url: '/?artist=Latest', push: true, options: { preserveScroll: false } };
    resolveRemoval({ ok: false, status: 409, json: async () => ({}) });
    assert.equal(await removing, false);
    assert.equal(refreshes.length, 1);
    assert.equal(refreshes[0].url, queued ? '/?artist=Latest' : '/view-data?artist=Later');
    assert.equal(refreshes[0].push, true);
    assert.equal(refreshes[0].options.preserveScroll, !queued);
    assert.equal(refreshes[0].options.restartIfSameUrl, true);
    assert.equal(context.requestOwnsCurrentViewState(8, 4), false);
    assert.equal(aborts, 1);
  });
}

for (const destination of ['original', 'other', 'closed']) {
  test(`successful delayed removal respects ${destination} modal ownership`, async () => {
    const album = { key: 'missing', inventory_status: 'missing', allowed_actions: { 'library.inventory.manage': true } };
    const other = { key: 'other' };
    let current = album;
    let resolveRemoval;
    let closed = 0;
    const overlay = { hidden: false };
    const context = loadHelper([album], {
      showAppConfirmDialog: async () => true,
      fetch: () => new Promise(resolve => { resolveRemoval = resolve; }),
      getCurrentTrackModalAlbum: () => current,
      getTrackModalElements: () => ({ overlay }),
      closeTrackModal() { closed += 1; current = null; overlay.hidden = true; },
      applyMissingAlbumRemovalToView() {}, loadProblematicFiles: async () => {}, showToast() {},
    });
    const removing = context.confirmMissingAlbumRemoval(album);
    await new Promise(resolve => setImmediate(resolve));
    if (destination === 'other') current = other;
    if (destination === 'closed') { current = null; overlay.hidden = true; }
    resolveRemoval({ ok: true, status: 200, json: async () => ({}) });
    assert.equal(await removing, true);
    assert.equal(closed, destination === 'original' ? 1 : 0);
    if (destination === 'other') {
      assert.equal(current, other);
      assert.equal(overlay.hidden, false);
    }
  });
}

test('missing album conflict keeps the card and refreshes both server-owned surfaces', async () => {
  const album = {
    key: 'transatlantic::smpte - the roine stolt mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    album_artist: 'Transatlantic',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
    allowed_actions: { 'library.inventory.manage': true },
  };
  const calls = {
    dialogs: [],
    fetches: [],
    galleryRefreshes: [],
    problematicRefreshes: [],
    toasts: [],
  };
  const context = loadHelper([album], {
    async showAppConfirmDialog(options) {
      calls.dialogs.push(options);
      return true;
    },
    async fetch(url, options) {
      calls.fetches.push([url, options]);
      return {
        ok: false,
        status: 409,
        async json() { return { error: 'Album Haven found this album again.' }; },
      };
    },
    buildUrl() {
      return '/view-data?artist=Transatlantic';
    },
    async fetchAndRender(...args) {
      calls.galleryRefreshes.push(JSON.parse(JSON.stringify(args)));
    },
    async loadProblematicFiles(...args) {
      calls.problematicRefreshes.push(args);
    },
    showToast(...args) {
      calls.toasts.push(args);
    },
  });

  const result = await context.confirmMissingAlbumRemoval(album);

  assert.equal(result, false);
  assert.equal(context.state.view.artist_groups[0].albums[0], album);
  assert.deepEqual(calls.dialogs, [context.buildMissingAlbumRemovalConfirmation(album)]);
  assert.equal(
    calls.fetches[0][0],
    '/api/library/albums/transatlantic%3A%3Asmpte%20-%20the%20roine%20stolt%20mixes/confirm-removal',
  );
  assert.equal(calls.fetches[0][1].method, 'POST');
  assert.deepEqual(calls.galleryRefreshes, [[
    '/view-data?artist=Transatlantic',
    false,
    { preserveScroll: true },
  ]]);
  assert.deepEqual(calls.problematicRefreshes, [[true]]);
  assert.deepEqual(calls.toasts, [[
    'Album Haven found this album again.',
    'info',
    3200,
  ]]);
});

for (const navigation of ['stay', 'closed', 'other-album', 'changed-during-load']) {
  test(`removal conflict refreshes only the still-owned album details (${navigation})`, async () => {
    const missing = { key: 'artist::returned', name: 'Returned', album_artist: 'Artist',
      inventory_status: 'missing', allowed_actions: { 'library.inventory.manage': true } };
    const active = { ...missing, inventory_status: 'active', tracks: [{ path: 'owned.flac' }] };
    const other = { key: 'other::album' };
    let current = navigation === 'other-album' ? other : missing;
    const overlay = { hidden: navigation === 'closed' };
    const loaded = [], invalidated = [], rendered = [];
    const context = loadHelper([missing], {
      showAppConfirmDialog: async () => true,
      fetch: async () => ({ ok: false, status: 409, json: async () => ({}) }),
      buildUrl: () => '/view-data', fetchAndRender: async () => {},
      loadProblematicFiles: async () => {}, showToast() {},
      getTrackModalElements: () => ({ overlay }),
      getCurrentTrackModalAlbum: () => current,
      invalidateHydratedTrackModalAlbumDetails: albums => invalidated.push(albums),
      invalidatePendingTrackModalLoad: () => ++context.state.ui.pendingTrackModalLoadToken,
      loadTrackModalAlbumDetails: async key => {
        loaded.push(key);
        if (navigation === 'changed-during-load') {
          current = other;
          ++context.state.ui.pendingTrackModalLoadToken;
        }
        return active;
      },
      openTrackModal: album => { current = album; rendered.push(album); },
    });
    context.state.ui = { pendingTrackModalLoadToken: 0, trackModalCoverLightboxGallery: false };
    assert.equal(await context.confirmMissingAlbumRemoval(missing), false);
    if (navigation === 'stay' || navigation === 'changed-during-load') {
      assert.deepEqual(loaded, [missing.key]);
      assert.equal(invalidated[0][0], missing);
    } else assert.deepEqual(loaded, []);
    if (navigation === 'stay') {
      assert.equal(current.inventory_status, 'active');
      assert.deepEqual(rendered, [active]);
    } else assert.deepEqual(rendered, []);
  });
}

test('successful missing album confirmation closes details and refreshes Problematic Files', async () => {
  const album = {
    key: 'transatlantic-roine-stolt-mixes',
    name: 'SMPTe - The Roine Stolt Mixes',
    inventory_status: 'missing',
    missing_since: '2026-09-03T12:00:00Z',
    allowed_actions: { 'library.inventory.manage': true },
  };
  const calls = { applied: [], closed: 0, problematicRefreshes: [] };
  const context = loadHelper([album], {
    getCurrentTrackModalAlbum: () => album,
    getTrackModalElements: () => ({ overlay: { hidden: false } }),
    async showAppConfirmDialog() { return true; },
    async fetch() {
      return {
        ok: true,
        status: 200,
        async json() {
          return { removed_album_key: album.key, album_count: 0, artist_count: 0 };
        },
      };
    },
    applyMissingAlbumRemovalToView(albumKey, payload) {
      calls.applied.push([albumKey, payload]);
    },
    closeTrackModal() { calls.closed += 1; },
    async loadProblematicFiles(...args) { calls.problematicRefreshes.push(args); },
    showToast() {},
  });

  const removed = await context.confirmMissingAlbumRemoval(album);

  assert.equal(removed, true);
  assert.deepEqual(calls.applied, [[album.key, {
    removed_album_key: album.key,
    album_count: 0,
    artist_count: 0,
  }]]);
  assert.equal(calls.closed, 1);
  assert.deepEqual(calls.problematicRefreshes, [[true]]);
});

test('track-modal cover gallery icon exposes only unseen automatic improvements', () => {
  const album = {
    key: 'automatic-improvement-album',
    name: 'Automatic Improvement Album',
    album_artist: 'Candidate Artist',
    cover_ref: 'C:\\Music\\Candidate Artist\\Automatic Improvement Album\\cover.jpg',
    tracks: [],
    cover_candidate_snapshot: {
      search_kind: 'automatic',
      automatic_improvement_revision: 2,
      seen_automatic_improvement_revision: 1,
      has_unseen_automatic_improvement: true,
    },
  };
  const { context, cover } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:automatic-improvement', cached: true }),
  });

  context.renderTrackModalRelease(album);

  assert.match(
    cover.innerHTML,
    /class="[^"\n]*\btrack-modal-cover-tool is-lookup has-unseen-automatic-improvement"/,
    'an unseen automatic improvement must add the red-dot state class to the gallery icon',
  );
  assert.match(
    cover.innerHTML,
    /aria-label="Open cover art look up gallery; new automatic cover candidate available"/,
    'the red-dot state must also be announced to assistive technology',
  );

  album.cover_candidate_snapshot = {
    ...album.cover_candidate_snapshot,
    seen_automatic_improvement_revision: 2,
    has_unseen_automatic_improvement: false,
  };
  context.renderTrackModalRelease(album);
  assert.doesNotMatch(cover.innerHTML, /has-unseen-automatic-improvement/);
  assert.match(
    cover.innerHTML,
    /aria-label="Open cover art look up gallery"/,
    'marking the current revision seen must restore the ordinary accessible label',
  );

  album.cover_candidate_snapshot = {
    ...album.cover_candidate_snapshot,
    automatic_improvement_revision: 3,
    has_unseen_automatic_improvement: true,
  };
  context.renderTrackModalRelease(album);
  assert.match(cover.innerHTML, /has-unseen-automatic-improvement/);

  album.cover_candidate_snapshot = {
    ...album.cover_candidate_snapshot,
    search_kind: 'manual',
    automatic_improvement_revision: 4,
    has_unseen_automatic_improvement: true,
  };
  context.renderTrackModalRelease(album);
  assert.doesNotMatch(
    cover.innerHTML,
    /has-unseen-automatic-improvement/,
    'manual lookup revisions must remain notification-owned and never set the album icon dot',
  );
});

test('track-modal cover cache miss still enters through the shared gallery preview loader', async () => {
  const networkResult = createDeferred();
  const { context, cover, loaderCalls, directFetchCalls } = createTrackModalCoverContext({
    resolvePreview: () => networkResult.promise,
  });

  context.renderTrackModalRelease(context.state.modalReleases[0]);

  assert.equal(loaderCalls.length, 1);
  assert.equal(cover.querySelector('img').getAttribute('src'), '');
  networkResult.resolve({ displayUrl: 'blob:shared-loader-network-result', cached: false });
  await flushTrackModalCoverWork();

  assert.equal(cover.querySelector('img').getAttribute('src'), 'blob:shared-loader-network-result');
  assert.deepEqual(directFetchCalls, []);
});

test('same-source track-modal refresh retains an in-flight cover and its loading state', () => {
  const pending = createDeferred();
  const { context, cover, loaderCalls } = createTrackModalCoverContext({
    resolvePreview: () => pending.promise,
  });
  const album = context.state.modalReleases[0];

  context.renderTrackModalRelease(album);
  const pendingImage = cover.querySelector('img');
  const pendingVisual = pendingImage.closest('.track-modal-cover-visual');
  assert.equal(pendingImage.complete, false);
  assert.equal(pendingVisual.classList.contains('is-loading'), true);

  context.renderTrackModalRelease({ ...album });

  const retainedImage = cover.querySelector('img');
  const retainedVisual = retainedImage.closest('.track-modal-cover-visual');
  assert.equal(retainedImage, pendingImage, 'a same-source refresh must not detach the decoding image');
  assert.equal(retainedImage.isConnected, true);
  assert.equal(retainedVisual.classList.contains('is-loading'), true);
  assert.equal(loaderCalls.length, 1, 'the retained in-flight image must keep its original shared load');
});

test('a same-source refresh during the first load still shows that cover when it arrives', async () => {
  const pending = createDeferred();
  const { context, cover } = createTrackModalCoverContext({ resolvePreview: () => pending.promise });
  const album = context.state.modalReleases[0];
  context.renderTrackModalRelease(album);
  context.renderTrackModalRelease({ ...album });

  pending.resolve({ displayUrl: 'blob:first-load' });
  await flushTrackModalCoverWork();

  assert.equal(cover.querySelector('img').getAttribute('src'), 'blob:first-load');
});

async function openDecodedTrackModalCover() {
  const previews = [];
  const harness = createTrackModalCoverContext({
    resolvePreview: () => {
      const preview = createDeferred();
      previews.push(preview);
      return preview.promise;
    },
  });
  const album = harness.context.state.modalReleases[0];
  harness.context.renderTrackModalRelease(album);
  const image = harness.cover.querySelector('img');
  previews[0].resolve({ displayUrl: 'blob:current-cover' });
  await flushTrackModalCoverWork();
  Object.assign(image, { complete: true, naturalWidth: 480 });
  image.setAttribute('data-cover-visual-state', 'ready');
  image.closest('.track-modal-cover-visual').classList.remove('is-loading');
  const showCover = (coverRef) => {
    const next = { ...album, cover_ref: coverRef };
    harness.context.state.modalReleases[0] = next;
    harness.context.renderTrackModalRelease(next);
  };
  return { ...harness, album, image, previews, showCover };
}

function assertDecodedCoverStillShown(cover, image) {
  assert.equal(cover.querySelector('img'), image, 'the decoded cover must stay mounted');
  assert.equal(image.isConnected, true);
  assert.equal(image.getAttribute('src'), 'blob:current-cover');
  assert.equal(image.getAttribute('data-cover-visual-state'), 'ready');
  assert.equal(image.closest('.track-modal-cover-visual').classList.contains('is-loading'), false);
}

test('a changed cover keeps the decoded one shown until its replacement has decoded', async () => {
  const { cover, image, loaderCalls, previews, showCover } = await openDecodedTrackModalCover();

  showCover('replacement-cover');
  assertDecodedCoverStillShown(cover, image);

  const replacement = loaderCalls[1].image;
  const decoded = createDeferred();
  replacement.decode = () => decoded.promise;
  previews[1].resolve({ displayUrl: 'blob:replacement-cover' });
  await flushTrackModalCoverWork();
  assertDecodedCoverStillShown(cover, image);

  Object.assign(replacement, { complete: true, naturalWidth: 480 });
  decoded.resolve();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(cover.querySelector('img'), replacement);
  assert.equal(replacement.isConnected, true);
  assert.equal(replacement.getAttribute('src'), 'blob:replacement-cover');
  assert.equal(replacement.closest('.track-modal-cover-visual').classList.contains('is-loading'), false);
});

test('a changed cover already decoded on the page replaces the shown one once its element decodes, with no second load', async () => {
  const { context, cover, image, loaderCalls, showCover } = await openDecodedTrackModalCover();
  const picked = new URL('/cover/picked-cover?size=480&v=fixture', 'http://127.0.0.1:4173/').href;
  context.document.images.push(Object.assign(context.document.createElement('img'), {
    currentSrc: picked, complete: true, naturalWidth: 480,
  }));
  const decoded = createDeferred();
  const decoding = [];
  TrackModalTestImage.prototype.decode = function decode() {
    decoding.push(this);
    return decoded.promise;
  };
  try {
    showCover('picked-cover');
    await flushTrackModalCoverWork();
    // The new element's src completes only in a later task: until it decodes, the shown cover stays.
    assertDecodedCoverStillShown(cover, image);
    assert.equal(decoding.length, 1);

    Object.assign(decoding[0], { complete: true, naturalWidth: 480 });
    decoded.resolve();
    await new Promise(resolve => setImmediate(resolve));
    const shown = cover.querySelector('img');
    assert.equal(shown, decoding[0]);
    assert.equal(shown.isConnected, true);
    assert.equal(shown.getAttribute('data-production-cover-src'), '/cover/picked-cover?size=480&v=fixture');
    assert.equal(shown.getAttribute('src'), '/cover/picked-cover?size=480&v=fixture');
    assert.equal(shown.closest('.track-modal-cover-visual').classList.contains('is-loading'), false);
    assert.equal(loaderCalls.length, 1, 'an already decoded cover needs no second load');
  } finally {
    delete TrackModalTestImage.prototype.decode;
  }
});

test('only the last of several cover changes replaces the decoded cover', async () => {
  const { cover, image, loaderCalls, previews, showCover } = await openDecodedTrackModalCover();

  showCover('second-cover');
  showCover('third-cover');
  assertDecodedCoverStillShown(cover, image);
  previews[1].resolve({ displayUrl: 'blob:second-cover' });
  await new Promise(resolve => setImmediate(resolve));
  assertDecodedCoverStillShown(cover, image);

  loaderCalls[2].image.decode = async () => {};
  previews[2].resolve({ displayUrl: 'blob:third-cover' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(cover.querySelector('img').getAttribute('src'), 'blob:third-cover');
});

test('changing back to the shown cover cancels the pending replacement', async () => {
  const { album, cover, image, previews, showCover } = await openDecodedTrackModalCover();

  showCover('replacement-cover');
  showCover(album.cover_ref);
  previews[1].resolve({ displayUrl: 'blob:replacement-cover' });
  await new Promise(resolve => setImmediate(resolve));
  assertDecodedCoverStillShown(cover, image);
});

test('a replacement that cannot decode falls back to the ordinary cover load and its error handling', async () => {
  const { cover, image, loaderCalls, previews, showCover } = await openDecodedTrackModalCover();

  showCover('broken-cover');
  loaderCalls[1].image.decode = async () => { throw new Error('undecodable'); };
  previews[1].resolve({ displayUrl: 'blob:broken-cover' });
  await new Promise(resolve => setImmediate(resolve));

  const fallback = cover.querySelector('img');
  assert.notEqual(fallback, image, 'a saved cover that fails must not keep showing the old one as if it were saved');
  assert.equal(loaderCalls.length, 3);
  assert.equal(loaderCalls[2].image, fallback);
  assert.equal(fallback.isConnected, true);
});

// FTC-ALBUM-DETAILS-045 (hosted run 48825551369): the gallery card shows its cover from the preview cache's object
// URL, so no page image's currentSrc is the cover's address. A reopen draws that held picture in its first frame.
test('a reopen whose cover is decoded only in the preview cache draws it on the first frame, with no second load', () => {
  const { context, cover, loaderCalls } = createTrackModalCoverContext({
    resolvePreview: () => { throw new Error('a held picture is never loaded again'); },
  });
  const album = context.state.modalReleases[0];
  const coverSrc = context.buildAlbumDisplayCoverUrl(album);
  const retained = [];
  context.galleryCoverPreviewCache = {
    heldDisplayUrl: (productionUrl) => (productionUrl === coverSrc ? 'blob:gallery-card-cover' : ''),
    retainImageObjectUrl: (image, objectUrl) => retained.push(objectUrl),
  };

  context.renderTrackModalRelease(album);

  const image = cover.querySelector('.track-modal-cover-visual img');
  assert.equal(image.getAttribute('src'), 'blob:gallery-card-cover');
  assert.equal(image.getAttribute('data-production-cover-src'), coverSrc);
  assert.deepEqual(retained, ['blob:gallery-card-cover']);
  assert.equal(loaderCalls.length, 0);
});

test('an unchanged cover is reused when the loader recorded its absolute URL', async () => {
  const { album, context, cover, image, loaderCalls } = await openDecodedTrackModalCover();
  image.setAttribute('data-production-cover-src', new URL(loaderCalls[0].productionUrl, 'http://127.0.0.1:4173/').href);

  context.renderTrackModalRelease({ ...album });

  assertDecodedCoverStillShown(cover, image);
  assert.equal(loaderCalls.length, 1, 'an unchanged cover needs no second load');
});

test('the loading view\'s cover, decoded before the details came, gets the load handling once', async () => {
  const { album, context, cover, image, loaderCalls } = await openDecodedTrackModalCover();
  image.setAttribute('data-loading-view-cover', '1');
  const handled = [];
  context.handleTrackModalCoverImageLoad = shown => handled.push(shown);

  context.renderTrackModalRelease({ ...album });
  context.renderTrackModalRelease({ ...album });

  assertDecodedCoverStillShown(cover, image);
  assert.deepEqual(handled, [image], 'it takes the sharp tier on a dense screen');
  assert.equal(loaderCalls.length, 1);
});

test('another album never keeps the previous album\'s decoded cover', async () => {
  const { context, cover, image } = await openDecodedTrackModalCover();
  const other = { key: 'other', name: 'Other Album', album_artist: 'Artist Alpha', cover_ref: 'other-cover', tracks: [] };
  context.state.modalReleases[0] = other;

  context.renderTrackModalRelease(other);

  assert.notEqual(cover.querySelector('img'), image);
});

test('a stale track-modal cover completion cannot reveal an earlier album over the current modal', async () => {
  const alpha = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    cover_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\cover.png',
    tracks: [],
  };
  const beta = {
    key: 'beta',
    name: 'Album Beta',
    album_artist: 'Artist Beta',
    cover_ref: 'C:\\Music\\Artist Beta\\Album Beta\\cover.png',
    tracks: [],
  };
  const pending = new Map([
    ['alpha', createDeferred()],
    ['beta', createDeferred()],
  ]);
  const { context, cover, loaderCalls } = createTrackModalCoverContext({
    albums: [alpha, beta],
    resolvePreview(productionUrl) {
      const key = productionUrl.includes('Album%20Alpha') ? 'alpha' : 'beta';
      return pending.get(key).promise;
    },
  });

  context.renderTrackModalRelease(alpha);
  const staleImage = cover.querySelector('img');
  context.state.modalReleaseIndex = 1;
  context.renderTrackModalRelease(beta);
  const currentImage = cover.querySelector('img');

  assert.notEqual(currentImage, staleImage);
  assert.equal(loaderCalls.length, 2);
  pending.get('alpha').resolve({ displayUrl: 'blob:stale-alpha', cached: true });
  await flushTrackModalCoverWork();

  assert.equal(staleImage.getAttribute('src'), '', 'the shared loader must reject a completion whose modal ownership is stale');
  assert.equal(currentImage.getAttribute('src'), '', 'the detached stale result must not appear in the current modal');

  pending.get('beta').resolve({ displayUrl: 'blob:current-beta', cached: true });
  await flushTrackModalCoverWork();
  assert.equal(cover.querySelector('img'), currentImage);
  assert.equal(currentImage.getAttribute('src'), 'blob:current-beta');
});

test('track modal shows the existing problem link from server-owned track state before utility data loads', () => {
  const trackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\18 Late Problem.flac';
  const album = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    tracks: [{
      path: trackPath,
      title: 'Late Problem',
      artist: 'Artist Alpha',
      album_artist: 'Artist Alpha',
      track_number: 18,
      is_problematic: true,
    }],
  };
  const { context, elements } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:problem-cover', cached: true }),
  });
  context.state.utility = { problematicFiles: [] };

  context.renderTrackModalRelease(album);

  assert.match(elements.list.innerHTML, /class="track-problem-link"/);
  assert.match(elements.list.innerHTML, /data-open-track-problematic="1"/);
  assert.match(elements.list.innerHTML, /aria-label="Open this track in Problematic Files"/);
  assert.match(elements.list.innerHTML, /data-track-path="C:\\Music\\Artist Alpha\\Album Alpha\\18 Late Problem\.flac"/);
});

test('track modal links an album track with an outside copy to the Problematic Files entry of that copy', () => {
  const trackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Copied.flac';
  const copyPath = 'C:\\Music\\Copied songs\\1-01 Copied.flac';
  const album = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    tracks: [{
      path: trackPath,
      title: 'Copied',
      artist: 'Artist Alpha',
      album_artist: 'Artist Alpha',
      track_number: 1,
      is_problematic: true,
      problem_reasons: ['Duplicate track outside album folder'],
      problem_track_path: copyPath,
    }],
  };
  const { context, elements } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:copy-cover', cached: true }),
  });
  context.state.utility = { problematicFiles: [] };

  context.renderTrackModalRelease(album);

  assert.match(elements.list.innerHTML, /data-track-path="C:\\Music\\Copied songs\\1-01 Copied\.flac"/);
});

test('album playback queue stores the canonical request key instead of the path identity', () => {
  const trackPath = 'C:\\Music\\Various Artists\\Featured Signal Collection\\01 Signal.flac';
  const album = {
    key: 'featured-on-relationship-42',
    album_ref: 'various-artists::featured-signal-collection',
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{ path: trackPath, title: 'Signal', artist: 'Solo Voice' }],
  };
  const context = loadHelper([album], {
    getAlbumRequestKey: (item) => String(item?.album_ref || item?.key || ''),
    getAlbumIdentity: () => trackPath,
  });
  context.state.player = { current: null, playbackQueue: null };

  context.setAlbumPlaybackQueue(album, trackPath);

  assert.equal(context.state.player.playbackQueue.albumRef, album.album_ref);
});

test('the end of a main CD plays on into the album\'s next main CD, never into a bonus disc', () => {
  const track = (disc, number, extra = {}) => ({
    path: `C:\\Music\\Harbor Lights\\CD${disc}\\${number}.flac`, title: `CD${disc} song ${number}`,
    track_number: number, disc_number: disc, ...extra,
  });
  const album = {
    key: 'harbor-lights', name: 'Harbor Lights', album_artist: 'Vela Coast',
    tracks: [track(2, 1), track(1, 2), track(1, 1), track(2, 2), track(3, 1, { disc_subtitle: 'Bonus Disc' })],
  };
  const context = loadHelper([album]);
  context.state.player = { current: { path: album.tracks[1].path }, playbackQueue: null };

  context.setAlbumPlaybackQueue(album, album.tracks[1].path);

  const queue = context.state.player.playbackQueue;
  assert.deepEqual(Array.from(queue.tracks, (item) => item.title),
    ['CD1 song 1', 'CD1 song 2', 'CD2 song 1', 'CD2 song 2']);
  assert.equal(queue.currentIndex, 1);
  assert.equal(context.peekNextQueuedTrack().title, 'CD2 song 1');
});

test('a bonus disc started on its own plays alone, and the matched release decides which discs are main', () => {
  const track = (disc, number) => ({
    path: `C:\\Music\\Quiet Tide\\CD${disc}\\${number}.flac`, title: `CD${disc} song ${number}`,
    track_number: number, disc_number: disc,
  });
  const album = {
    key: 'quiet-tide', name: 'Quiet Tide', album_artist: 'Vela Coast',
    musicbrainz_release: { last_main_disc_number: 1 },
    tracks: [track(1, 1), track(1, 2), track(2, 1), track(2, 2)],
  };
  const context = loadHelper([album]);

  context.state.player = { current: { path: album.tracks[1].path }, playbackQueue: null };
  context.setAlbumPlaybackQueue(album, album.tracks[1].path);
  assert.deepEqual(Array.from(context.state.player.playbackQueue.tracks, (item) => item.title),
    ['CD1 song 1', 'CD1 song 2']);

  context.state.player = { current: { path: album.tracks[2].path }, playbackQueue: null };
  context.setAlbumPlaybackQueue(album, album.tracks[2].path);
  assert.deepEqual(Array.from(context.state.player.playbackQueue.tracks, (item) => item.title),
    ['CD2 song 1', 'CD2 song 2']);
});

test('cross-album continuity peek is side-effect free until the exact boundary consumes it', () => {
  const firstPath = 'C:\\Music\\Artist\\First\\01.flac';
  const secondPath = 'C:\\Music\\Artist\\Second\\01.flac';
  const first = {
    key: 'first', name: 'First', album_artist: 'Artist',
    tracks: [{ path: firstPath, title: 'First' }],
    playback_context: {
      kind: 'artist_page', end_behavior: 'continue', ordered_album_refs: ['first', 'second'],
      albums: [{ album_ref: 'first', can_play: true }, { album_ref: 'second', can_play: true }],
    },
  };
  const second = {
    key: 'second', name: 'Second', album_artist: 'Artist',
    tracks: [{ path: secondPath, title: 'Second' }],
  };
  const context = loadHelper([first, second]);
  context.state.player = { current: { path: firstPath }, playbackQueue: null };
  context.setAlbumPlaybackQueue(first, firstPath);
  const originalQueue = context.state.player.playbackQueue;

  const firstPeek = context.peekNextQueuedTrack();
  const secondPeek = context.peekNextQueuedTrack();

  assert.equal(firstPeek.path, secondPath);
  assert.deepEqual(
    JSON.parse(JSON.stringify(secondPeek)),
    JSON.parse(JSON.stringify(firstPeek)),
    'repeated preparation sees one stable queued identity',
  );
  assert.strictEqual(context.state.player.playbackQueue, originalQueue, 'peek cannot cross albums eagerly');
  assert.equal(originalQueue.albumRef, 'first');
  assert.equal(originalQueue.currentIndex, 0);

  const consumed = context.getNextQueuedTrack();
  assert.equal(consumed.path, firstPeek.path);
  assert.equal(context.state.player.playbackQueue.albumRef, 'second');
  assert.equal(context.state.player.playbackQueue.currentIndex, 0);
});

test('only the immediate successor inside the current album queue is a consecutive album boundary', () => {
  const paths = ['01', '02', '03'].map((number) => `/music/artist/first/${number}.flac`);
  const nextAlbumPath = '/music/artist/second/01.flac';
  const first = {
    key: 'first', name: 'First', album_artist: 'Artist',
    tracks: paths.map((path, index) => ({ path, title: `Track ${index + 1}` })),
    playback_context: {
      kind: 'artist_page', end_behavior: 'continue', ordered_album_refs: ['first', 'second'],
      albums: [{ album_ref: 'first', can_play: true }, { album_ref: 'second', can_play: true }],
    },
  };
  const second = {
    key: 'second', name: 'Second', album_artist: 'Artist',
    tracks: [{ path: nextAlbumPath, title: 'Second' }],
  };
  const context = loadHelper([first, second]);
  context.state.player = { current: { path: paths[0] }, playbackQueue: null };
  context.setAlbumPlaybackQueue(first, paths[0]);
  const { tracks } = context.state.player.playbackQueue;

  assert.equal(context.isConsecutiveAlbumSuccessor(context.peekNextQueuedTrack()), true);
  assert.equal(context.isConsecutiveAlbumSuccessor(tracks[2]), false, 'a skipped queue entry is not adjacent');
  assert.equal(context.isConsecutiveAlbumSuccessor({ ...tracks[1] }), false, 'only the queued entry itself qualifies');

  context.state.player.current = { path: paths[2] };
  const continuation = context.peekNextQueuedTrack();
  assert.equal(continuation.path, nextAlbumPath);
  assert.equal(context.isConsecutiveAlbumSuccessor(continuation), false, 'continuing into another album never qualifies');

  context.state.player.current = null;
  assert.equal(context.isConsecutiveAlbumSuccessor(tracks[1]), false, 'an unknown current track never qualifies');
  context.state.player.current = { path: paths[0] };
  delete context.state.player.playbackQueue.albumRef;
  assert.equal(context.isConsecutiveAlbumSuccessor(tracks[1]), false, 'a queue without a concrete album never qualifies');
});

test('Various Artists modal playback preserves album artist in markup and queue payloads', () => {
  const trackPath = 'C:\\Music\\Various Artists\\Featured Signal Collection\\01 - Credit Signal 1.mp3';
  const album = {
    key: 'various-artists-featured-signal-collection',
    name: 'Featured Signal Collection',
    album_artist: 'Various Artists',
    tracks: [{
      path: trackPath,
      title: 'Clean Signal (feat. Featured Voice)',
      artist: 'Solo Voice',
      album_artist: 'Various Artists',
      album: 'Featured Signal Collection',
      track_number: 1,
    }],
  };
  const { context, elements } = createTrackModalCoverContext({
    albums: [album],
    resolvePreview: async () => ({ displayUrl: 'blob:various-artists-cover', cached: true }),
  });
  context.renderTrackModalRelease(album);
  context.setAlbumPlaybackQueue(album, trackPath);

  assert.match(elements.list.innerHTML, /data-track-artist="Solo Voice"/);
  assert.match(elements.list.innerHTML, /data-track-album-artist="Various Artists"/);
  assert.equal(context.state.player.playbackQueue.tracks[0].artist, 'Solo Voice');
  assert.equal(context.state.player.playbackQueue.tracks[0].albumArtist, 'Various Artists');
  assert.strictEqual(context.state.player.playbackQueue.albumSnapshot, album);
});

{
  const alphaTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac';
  const betaTrackPath = 'C:\\Music\\Artist Alpha\\Album Beta\\01 Track.flac';
  const alpha = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    tracks: [
      {
        path: alphaTrackPath,
        title: 'Track One',
        artist: 'Artist Alpha',
        album_artist: 'Artist Alpha',
        album: 'Album Alpha',
      },
    ],
    playback_context: {
      kind: 'artist_page',
      end_behavior: 'continue',
      ordered_album_refs: ['alpha', 'beta'],
      albums: [
        { album_ref: 'alpha', can_play: true },
        { album_ref: 'beta', can_play: true },
      ],
    },
  };
  const beta = {
    key: 'beta',
    name: 'Album Beta',
    album_artist: 'Artist Alpha',
    year: 2002,
    tracks: [
      {
        path: betaTrackPath,
        title: 'Track Two',
        artist: 'Artist Alpha',
        album_artist: 'Artist Alpha',
        album: 'Album Beta',
      },
    ],
  };

  const context = loadHelper([alpha, beta]);
  context.state.player = {
    current: { path: alphaTrackPath },
    playbackQueue: null,
  };
  context.setAlbumPlaybackQueue(alpha, alphaTrackPath);
  const advancedTrack = context.getNextQueuedTrack();

  assert.deepEqual(
    JSON.parse(JSON.stringify(advancedTrack)),
    {
      src: `/track?path=${encodeURIComponent(betaTrackPath)}`,
      path: betaTrackPath,
      title: 'Track Two',
      artist: 'Artist Alpha',
      albumArtist: 'Artist Alpha',
      album: 'Album Beta',
      coverRef: '',
      durationSeconds: 0,
      year: '2002',
    },
  );
  assert.equal(context.state.player.playbackQueue.currentIndex, 0);
  assert.equal(context.state.player.playbackQueue.albumRef, 'beta');
  assert.strictEqual(context.state.player.playbackQueue.albumSnapshot, beta);
}

{
  const alphaTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac';
  const betaTrackPath = 'C:\\Music\\Artist Alpha\\Album Beta\\01 Track.flac';
  const alpha = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    tracks: [{ path: alphaTrackPath, title: 'Track One', artist: 'Artist Alpha', album: 'Album Alpha' }],
    playback_context: {
      kind: 'artist_page',
      end_behavior: 'stop',
      ordered_album_refs: ['alpha', 'beta'],
      albums: [
        { album_ref: 'alpha', can_play: true },
        { album_ref: 'beta', can_play: true },
      ],
    },
  };
  const beta = {
    key: 'beta',
    name: 'Album Beta',
    album_artist: 'Artist Alpha',
    year: 2002,
    tracks: [{ path: betaTrackPath, title: 'Track Two', artist: 'Artist Alpha', album: 'Album Beta' }],
  };

  const context = loadHelper([alpha, beta], {
    resolveGalleryPlaybackEndBehavior(playbackContext) {
      return playbackContext?.kind === 'artist_page' ? 'continue' : String(playbackContext?.end_behavior || '');
    },
  });
  context.state.player = {
    current: { path: alphaTrackPath },
    playbackQueue: null,
  };
  context.setAlbumPlaybackQueue(alpha, alphaTrackPath);
  const advancedTrack = context.getNextQueuedTrack();

  assert.equal(advancedTrack?.path, betaTrackPath);
  assert.equal(context.state.player.playbackQueue?.albumRef, 'beta');
}

{
  const alphaTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac';
  const betaTrackPath = 'C:\\Music\\Artist Alpha\\Album Beta\\01 Track.flac';
  const alpha = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    tracks: [{ path: alphaTrackPath, title: 'Track One', artist: 'Artist Alpha', album: 'Album Alpha' }],
    playback_context: {
      kind: 'album_top',
      end_behavior: 'continue',
      ordered_album_refs: ['alpha', 'beta'],
      albums: [
        { album_ref: 'alpha', can_play: true },
        { album_ref: 'beta', can_play: true },
      ],
    },
  };
  const beta = {
    key: 'beta',
    name: 'Album Beta',
    album_artist: 'Artist Alpha',
    year: 2002,
    tracks: [{ path: betaTrackPath, title: 'Track Two', artist: 'Artist Alpha', album: 'Album Beta' }],
  };

  const context = loadHelper([alpha, beta], {
    resolveGalleryPlaybackEndBehavior(playbackContext) {
      return playbackContext?.kind === 'album_top' ? 'stop' : String(playbackContext?.end_behavior || '');
    },
  });
  context.state.player = {
    current: { path: alphaTrackPath },
    playbackQueue: null,
  };
  context.setAlbumPlaybackQueue(alpha, alphaTrackPath);
  const advancedTrack = context.getNextQueuedTrack();

  assert.equal(advancedTrack, null);
  assert.equal(context.state.player.playbackQueue, null);
}

{
  const alphaTrackPath = 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac';
  const betaTrackPath = 'C:\\Music\\Artist Alpha\\Album Beta\\01 Track.flac';
  const alpha = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    tracks: [{ path: alphaTrackPath, title: 'Track One', artist: 'Artist Alpha', album: 'Album Alpha' }],
    playback_context: {
      kind: 'album_top',
      end_behavior: 'continue',
      ordered_album_refs: ['alpha', 'beta'],
      albums: [
        { album_ref: 'alpha', can_play: true },
        { album_ref: 'beta', can_play: true },
      ],
    },
  };
  const beta = {
    key: 'beta',
    name: 'Album Beta',
    album_artist: 'Artist Alpha',
    year: 2002,
    tracks: [{ path: betaTrackPath, title: 'Track Two', artist: 'Artist Alpha', album: 'Album Beta' }],
  };

  const context = loadHelper([alpha, beta], {
    canEmitPlaybackSessionSideEffects() {
      return false;
    },
  });
  context.state.player = {
    current: { path: alphaTrackPath },
    playbackQueue: null,
  };
  context.setAlbumPlaybackQueue(alpha, alphaTrackPath);
  const advancedTrack = context.getNextQueuedTrack();

  assert.equal(advancedTrack, null);
  assert.equal(context.state.player.playbackQueue, null);
}

{
  const album = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    tracks: [{ path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac' }],
  };
  const cover = { innerHTML: '' };
  const title = { textContent: '' };
  const subtitle = { textContent: '' };
  const list = { innerHTML: '' };
  const footer = { hidden: true, textContent: '', innerHTML: '' };
  const tabs = { hidden: true, innerHTML: '' };
  const duplicateWarning = { hidden: true, innerHTML: '' };
  const duplicateTabs = { hidden: true, innerHTML: '' };
  const folder = { dataset: {} };
  const editTags = { dataset: {} };
  const context = {
    ButtonComponent,
    console,
    document: {
      getElementById() {
        return null;
      },
    },
    state: {
      player: {
        current: null,
      },
      modalReleases: [album],
      modalReleaseIndex: 0,
      modalDuplicateSourceIndices: {},
      view: {
        artist_groups: [{ artist: 'Artist Alpha', albums: [album] }],
        primary_artist_groups: [],
        family_artist_groups: [],
        ignored_version_keys: [],
        manual_version_links: {},
      },
    },
    getTrackModalElements() {
      return {
        overlay: {},
        cover,
        title,
        subtitle,
        list,
        footer,
        tabs,
        duplicateWarning,
        duplicateTabs,
        folder,
        editTags,
      };
    },
    getAlbumIdentity(item) {
      return String(item?.key || '');
    },
    escapeHtml(value) {
      return String(value);
    },
    albumHasDisplayCover() {
      return true;
    },
    buildAlbumDisplayCoverUrl() {
      return '/cover.png';
    },
    buildAlbumCoverSourceMarkersHtml() {
      return '';
    },
    formatAlbumDuration() {
      return '';
    },
    getPlayerPlaybackSnapshot() {
      return {
        paused: true,
        ended: false,
        currentTime: 0,
        duration: 0,
      };
    },
    formatTrackDuration() {
      return '0:00';
    },
    formatLoopTime() {
      return '0:00';
    },
    getProblematicAlbumForTrackPath() {
      return null;
    },
    refreshTrackModalPlaybackState() {},
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderTrackModalRelease(album);

  assert.equal(folder.dataset.album, '');
  assert.equal(folder.dataset.albumKey, 'alpha');
  assert.equal(editTags.dataset.album, '');
  assert.equal(editTags.dataset.albumKey, 'alpha');
  assert.match(cover.innerHTML, /data-album-key="alpha"/);
  assert.doesNotMatch(cover.innerHTML, /data-album="/);
}

test('Album Details labels duplicate sources as copies while preserving active source content', () => {
  const album = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    tracks: [{ path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac' }],
    duplicate_sources: [
      {
        folder_name: 'Folder A',
        total_duration_display: '40:00',
        tracks: [{ path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac' }],
      },
      {
        folder_name: 'Folder B',
        total_duration_display: '40:01',
        tracks: [{ path: 'D:\\Mirror\\Artist Alpha\\Album Alpha\\01 Track.flac' }],
      },
    ],
  };
  const context = {
    ButtonComponent,
    console,
    document: {
      getElementById() {
        return null;
      },
      querySelectorAll() {
        return [];
      },
    },
    state: {
      player: {
        current: null,
      },
      modalReleases: [album],
      modalReleaseIndex: 0,
      modalDuplicateSourceIndices: {},
      view: {
        artist_groups: [{ artist: 'Artist Alpha', albums: [album] }],
        primary_artist_groups: [],
        family_artist_groups: [],
        ignored_version_keys: [],
        manual_version_links: {},
      },
    },
    getAlbumIdentity(item) {
      return String(item?.key || '');
    },
    escapeHtml(value) {
      return String(value);
    },
    albumHasDisplayCover() {
      return false;
    },
    buildAlbumCoverSourceMarkersHtml() {
      return '';
    },
    formatAlbumDuration() {
      return '';
    },
    getPlayerPlaybackSnapshot() {
      return {
        paused: true,
        ended: false,
        currentTime: 0,
        duration: 0,
      };
    },
    formatTrackDuration() {
      return '0:00';
    },
    formatLoopTime() {
      return '0:00';
    },
    getProblematicAlbumForTrackPath() {
      return null;
    },
    refreshTrackModalPlaybackState() {},
  };
  const duplicateWarning = { hidden: true, innerHTML: '' };
  const duplicateTabs = { hidden: true, innerHTML: '' };
  const baseElements = {
    overlay: {},
    cover: { innerHTML: '' },
    title: { textContent: '' },
    subtitle: { textContent: '' },
    list: { innerHTML: '' },
    footer: { hidden: true, textContent: '', innerHTML: '' },
    tabs: { hidden: true, innerHTML: '' },
    duplicateWarning,
    duplicateTabs,
    folder: { dataset: {} },
    editTags: { dataset: {} },
  };
  context.getTrackModalElements = () => baseElements;
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  album.total_duration_display = '1:20:01';
  for (const component of albumUiComponentSources) vm.runInContext(component.source, context, { filename: component.filename });

  context.renderTrackModalRelease(album);

  assert.equal(duplicateTabs.hidden, false);
  assert.deepEqual(
    Array.from(
      duplicateTabs.innerHTML.matchAll(/<button class="track-modal-duplicate-tab[^>]*>\s*([^<]*?)\s*<\/button>/g),
      (match) => match[1].trim(),
    ),
    // Owner decision 2026-12-07 (replacing FEAT-DUP-004's "Files N" of 2026-12-01): each copy's tab is "Copy N".
    ['Copy 1', 'Copy 2'],
  );
  assert.match(duplicateTabs.innerHTML, /class="track-modal-duplicate-tab is-active"[^>]*data-track-duplicate-source-index="0"/);
  assert.match(duplicateTabs.innerHTML, /title="Folder A"/);
  assert.match(duplicateTabs.innerHTML, /title="Folder B"/);
  // Owner (2026-12-07): each copy's folder opens from its own tab; the alert keeps only its title and message.
  assert.match(duplicateTabs.innerHTML, /data-open-track-modal-duplicate-folder="1" data-album-key="alpha" data-duplicate-source-index="0"/);
  assert.match(duplicateTabs.innerHTML, /data-open-track-modal-duplicate-folder="1" data-album-key="alpha" data-duplicate-source-index="1"/);
  assert.match(duplicateWarning.innerHTML, /data-on-page-alert="warning"/);
  assert.match(duplicateWarning.innerHTML, /Duplicate album files/);
  assert.match(duplicateWarning.innerHTML, /Album seems to have duplicate files:/);
  assert.doesNotMatch(duplicateWarning.innerHTML, /<button|data-duplicate-source-index|action-button__badge/);
  assert.match(baseElements.list.innerHTML, /Total Length: 40:00/);
  context.state.modalDuplicateSourceIndices.alpha = 1;
  context.renderTrackModalRelease(album);
  assert.match(duplicateTabs.innerHTML, /class="track-modal-duplicate-tab is-active"[^>]*data-track-duplicate-source-index="1"/);
  assert.equal(context.state.modalDuplicateSourceIndices.alpha, 1);
  assert.match(baseElements.list.innerHTML, /Total Length: 40:01/);
  assert.doesNotMatch(baseElements.list.innerHTML, /Total Length: 1:20:01/);
});

// Owner (2026-12-07): Album Details opens on the copy of the card it was opened from. Two cards (a band and its
// singer's album artist, linked by Artist Family) list the same two copies; each card's own tracks name its copy.
test('Album Details opens on the duplicate copy of the card it was opened from', () => {
  const copyOneTracks = [
    { path: 'ref-copy-1-track-1', title: 'Copy One Song', duration_seconds: 60 },
    { path: 'ref-copy-1-track-2', title: 'Copy One Other', duration_seconds: 60 },
  ];
  const copyTwoTracks = [
    { path: 'ref-copy-2-track-1', title: 'Copy Two Song', duration_seconds: 61 },
    { path: 'ref-copy-2-track-2', title: 'Copy Two Other', duration_seconds: 61 },
  ];
  const duplicateSources = [
    { folder_name: 'Band Folder', total_duration_display: '2:00', tracks: copyOneTracks },
    { folder_name: 'Singer Folder', total_duration_display: '2:02', tracks: copyTwoTracks },
  ];
  const bandCard = { key: 'band-card', name: 'Shared Album', album_artist: 'Band', year: 2007, tracks: copyOneTracks, duplicate_sources: duplicateSources };
  const singerCard = { key: 'singer-card', name: 'Shared Album', album_artist: 'Singer', year: 2007, tracks: copyTwoTracks, duplicate_sources: duplicateSources };
  // Same-folder copies (FLAC and MP3 of one album) both belong to the one card: it names no single copy.
  const sameFolderCard = {
    key: 'same-folder-card', name: 'Shared Album', album_artist: 'Band', year: 2007,
    tracks: [...copyOneTracks, ...copyTwoTracks], duplicate_sources: duplicateSources,
  };
  const duplicateTabs = { hidden: true, innerHTML: '' };
  const list = { innerHTML: '' };
  const elements = {
    overlay: {},
    cover: { innerHTML: '' },
    title: { textContent: '' },
    subtitle: { textContent: '' },
    list,
    footer: { hidden: true, textContent: '', innerHTML: '' },
    tabs: { hidden: true, innerHTML: '' },
    duplicateWarning: { hidden: true, innerHTML: '' },
    duplicateTabs,
    folder: { dataset: {} },
    editTags: { dataset: {} },
  };
  const context = {
    ButtonComponent,
    console,
    document: { getElementById() { return null; }, querySelectorAll() { return []; } },
    state: {
      player: { current: null },
      modalReleases: [singerCard],
      modalReleaseIndex: 0,
      modalDuplicateSourceIndices: {},
      view: {
        artist_groups: [{ artist: 'Band', albums: [bandCard] }, { artist: 'Singer', albums: [singerCard] }],
        primary_artist_groups: [],
        family_artist_groups: [],
        ignored_version_keys: [],
        manual_version_links: {},
      },
    },
    getTrackModalElements: () => elements,
    getAlbumIdentity: (item) => String(item?.key || ''),
    escapeHtml: (value) => String(value),
    albumHasDisplayCover: () => false,
    buildAlbumCoverSourceMarkersHtml: () => '',
    formatAlbumDuration: () => '',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false, currentTime: 0, duration: 0 }),
    formatTrackDuration: () => '0:00',
    formatLoopTime: () => '0:00',
    getProblematicAlbumForTrackPath: () => null,
    refreshTrackModalPlaybackState() {},
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  for (const component of albumUiComponentSources) vm.runInContext(component.source, context, { filename: component.filename });
  const activeIndex = () => duplicateTabs.innerHTML.match(
    /class="track-modal-duplicate-tab is-active"[^>]*data-track-duplicate-source-index="(\d+)"/,
  )?.[1];

  context.renderTrackModalRelease(singerCard);
  assert.equal(activeIndex(), '1');
  assert.match(list.innerHTML, /Copy Two Song/);
  assert.doesNotMatch(list.innerHTML, /Copy One Song/);
  assert.match(list.innerHTML, /Total Length: 2:02/);

  context.state.modalReleases = [bandCard];
  context.renderTrackModalRelease(bandCard);
  assert.equal(activeIndex(), '0');
  assert.match(list.innerHTML, /Copy One Song/);
  assert.doesNotMatch(list.innerHTML, /Copy Two Song/);

  // A copy chosen inside the open Album Details stays chosen while it stays open.
  context.state.modalDuplicateSourceIndices['band-card'] = 1;
  context.renderTrackModalRelease(bandCard);
  assert.equal(activeIndex(), '1');
  assert.match(list.innerHTML, /Copy Two Song/);

  context.state.modalReleases = [sameFolderCard];
  context.renderTrackModalRelease(sameFolderCard);
  assert.equal(activeIndex(), '0');
});

{
  const album = {
    key: 'alpha',
    name: 'Album Alpha',
    album_artist: 'Artist Alpha',
    year: 2001,
    tracks: [
      {
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac',
        title: 'Track One',
        artist: 'Artist Alpha',
        album_artist: 'Artist Alpha',
        track_number: 1,
        duration_seconds: 180,
      },
      {
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\02 Track.flac',
        title: 'Track Two (feat. Guest Singer)',
        artist: 'Solo Voice / Guest Singer',
        album_artist: 'Artist Alpha',
        track_number: 2,
        duration_seconds: 245,
      },
      {
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\03 Track.flac',
        title: 'Track Three',
        artist: 'Plain Performer',
        album_artist: 'Artist Alpha',
        track_number: 3,
        duration_seconds: 195,
      },
      {
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\04 Track.flac',
        title: 'Track Four',
        artist: 'Artist Alpha feat. Julien Jacob',
        album_artist: 'Artist Alpha',
        track_number: 4,
        duration_seconds: 205,
      },
    ],
    track_rows: [
      {
        track_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac',
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\01 Track.flac',
        title: 'Track One',
        track_number: 1,
        secondary_artist: null,
        duration_seconds: 180,
      },
      {
        track_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\02 Track.flac',
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\02 Track.flac',
        title: 'Track Two',
        track_number: 2,
        secondary_artist: 'Solo Voice / feat. Guest Singer',
        duration_seconds: 245,
      },
      {
        track_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\03 Track.flac',
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\03 Track.flac',
        title: 'Track Three',
        track_number: 3,
        secondary_artist: 'Plain Performer',
        duration_seconds: 195,
      },
      {
        track_ref: 'C:\\Music\\Artist Alpha\\Album Alpha\\04 Track.flac',
        path: 'C:\\Music\\Artist Alpha\\Album Alpha\\04 Track.flac',
        title: 'Track Four',
        track_number: 4,
        secondary_artist: 'feat. Julien Jacob',
        duration_seconds: 205,
      },
    ],
  };
  const list = { innerHTML: '' };
  const elements = {
    overlay: {},
    cover: { innerHTML: '' },
    title: { textContent: '' },
    subtitle: { textContent: '' },
    list,
    footer: { hidden: true, textContent: '', innerHTML: '' },
    tabs: { hidden: true, innerHTML: '' },
    duplicateWarning: { hidden: true, innerHTML: '' },
    duplicateTabs: { hidden: true, innerHTML: '' },
    folder: { dataset: {} },
    editTags: { dataset: {} },
  };
  const context = {
    ButtonComponent,
    console,
    document: {
      getElementById() {
        return null;
      },
      querySelectorAll() {
        return [];
      },
    },
    state: {
      player: {
        current: null,
      },
      modalReleases: [album],
      modalReleaseIndex: 0,
      modalDuplicateSourceIndices: {},
      view: {
        artist_groups: [{ artist: 'Artist Alpha', albums: [album] }],
        primary_artist_groups: [],
        family_artist_groups: [],
        ignored_version_keys: [],
        manual_version_links: {},
      },
    },
    getAlbumIdentity(item) {
      return String(item?.key || '');
    },
    escapeHtml(value) {
      return String(value);
    },
    albumHasDisplayCover() {
      return false;
    },
    buildAlbumCoverSourceMarkersHtml() {
      return '';
    },
    formatAlbumDuration() {
      return '';
    },
    getPlayerPlaybackSnapshot() {
      return {
        paused: true,
        ended: false,
        currentTime: 0,
        duration: 0,
      };
    },
    formatTrackDuration() {
      return '0:00';
    },
    formatLoopTime() {
      return '0:00';
    },
    getProblematicAlbumForTrackPath() {
      return null;
    },
    refreshTrackModalPlaybackState() {},
    getTrackModalElements() {
      return elements;
    },
  };

  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  context.renderTrackModalRelease(album);

  assert.match(
    list.innerHTML,
    /<span class="track-title">Track One<\/span>/,
  );
  assert.match(
    list.innerHTML,
    /<span class="track-title">Track Two<span class="track-artist-name">Solo Voice \/ feat\. Guest Singer<\/span><\/span>/,
  );
  assert.match(
    list.innerHTML,
    /<span class="track-title">Track Three<span class="track-artist-name">Plain Performer<\/span><\/span>/,
  );
  assert.match(
    list.innerHTML,
    /<span class="track-title">Track Four<span class="track-artist-name">feat\. Julien Jacob<\/span><\/span>/,
  );
  assert.match(list.innerHTML, /data-track-title="Track One"/);
  assert.match(list.innerHTML, /data-track-artist="Artist Alpha"/);
  assert.match(list.innerHTML, /data-track-title="Track Two \(feat\. Guest Singer\)"/);
  assert.match(list.innerHTML, /data-track-artist="Solo Voice \/ Guest Singer"/);
  assert.match(list.innerHTML, /data-track-title="Track Three"/);
  assert.match(list.innerHTML, /data-track-artist="Plain Performer"/);
  assert.match(list.innerHTML, /data-track-title="Track Four"/);
  assert.match(list.innerHTML, /data-track-artist="Artist Alpha feat\. Julien Jacob"/);

  const queue = context.buildQueueTracksForAlbum(
    album,
    'C:\\Music\\Artist Alpha\\Album Alpha\\02 Track.flac',
  );
  assert.equal(queue.tracks[0].title, 'Track One');
  assert.equal(queue.tracks[0].artist, 'Artist Alpha');
  assert.equal(queue.tracks[1].title, 'Track Two (feat. Guest Singer)');
  assert.equal(queue.tracks[1].artist, 'Solo Voice / Guest Singer');
  assert.equal(queue.tracks[2].title, 'Track Three');
  assert.equal(queue.tracks[2].artist, 'Plain Performer');
  assert.equal(queue.tracks[3].title, 'Track Four');
  assert.equal(queue.tracks[3].artist, 'Artist Alpha feat. Julien Jacob');

}

{
  const previewAlbum = {
    key: 'original',
    name: 'Lightbulb Sun',
    album_artist: 'Porcupine Tree',
    year: 2000,
    preview_only: true,
    tracks: [],
  };
  const hydratedAlbum = {
    key: 'original',
    name: 'Lightbulb Sun',
    album_artist: 'Porcupine Tree',
    year: 2000,
    tracks: [{ path: 'C:\\Music\\Porcupine Tree\\Lightbulb Sun\\01 - Lightbulb Sun.flac' }],
  };
  const specialEdition = {
    key: 'special-edition',
    name: 'Lightbulb Sun (Special Edition)',
    album_artist: 'Porcupine Tree',
    year: 2000,
    edition: 'Special Edition',
    release_date: '2000-11-21',
    preview_only: true,
    tracks: [],
  };

  const context = loadHelper([previewAlbum, specialEdition]);
  const releaseSet = context.getAlbumReleaseSet(hydratedAlbum);

  assert.equal(releaseSet.releases[0].key, 'original');
  assert.equal(Array.isArray(releaseSet.releases[0].tracks), true);
  assert.equal(releaseSet.releases[0].tracks.length, 1);
  assert.equal(releaseSet.releases[0].preview_only, undefined);
  assert.equal(releaseSet.releases[1].key, 'special-edition');
  assert.equal(releaseSet.selectedIndex, 0);
}

{
  const original = {
    key: 'original',
    name: 'Lightbulb Sun',
    album_artist: 'Porcupine Tree',
    year: 2000,
  };
  const specialEdition = {
    key: 'special-edition',
    name: 'Lightbulb Sun (Special Edition)',
    album_artist: 'Porcupine Tree',
    year: 2000,
    edition: 'Special Edition',
    release_date: '2000-11-21',
  };

  const context = loadHelper([original, specialEdition]);
  const releaseSet = context.getAlbumReleaseSet(original);
  const releaseKeys = Array.from(releaseSet.releases, (item) => item.key);
  const tabLabels = Array.from(releaseSet.releases, (item) => item.tabLabel);

  assert.deepEqual(
    releaseKeys,
    ['original', 'special-edition'],
  );
  assert.equal(releaseSet.selectedIndex, 0);
  assert.deepEqual(
    tabLabels,
    ['Original - 2000', 'Special Edition - 2000'],
  );
}


test('Album Details passes exact explicit bonus and main durations to final summary', () => {
  let config;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: '' } },
    document: { documentElement: { getAttribute: () => null } },
    formatAlbumDuration: (seconds) => `${seconds}s`,
    formatTrackDuration: () => '',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(value) { config = value; return 'table'; },
  });
  context.buildTrackListHtml([
    { path: 'main.flac', title: 'Main', disc_number: 1, duration_seconds: 180 },
    { path: 'bonus.flac', title: 'Bonus', disc_number: 2, disc_number_raw: 'Bonus Disc', duration_seconds: 1350 },
  ], { total_duration_seconds: 1530 });
  assert.equal(config.mainLength, '180s');
  assert.equal(config.bonusLength, '1350s');
  context.buildTrackListHtml([
    { path: 'bonus-title.flac', title: 'Bonus', duration_seconds: 180 },
  ], { total_duration_seconds: 180 });
  assert.equal(config.bonusLength, '');
});

test('every version tab after the original offers Separate release through the shared album menu', async () => {
  const menu = { hidden: true, dataset: {}, style: {}, innerHTML: '' };
  const calls = [];
  const context = loadHelper([], {
    escapeHtml: value => String(value),
    isMobileClient: () => false,
    usesMobilePageLayout: () => false,
    ensureAlbumCardContextMenu: () => menu,
    placePointerMenu: (target, x, y) => { target.style.left = `${x}px`; target.style.top = `${y}px`; },
    hideAlbumCardContextMenu: () => { menu.hidden = true; menu.dataset.menuKind = ''; },
    document: { getElementById: (id) => (id === 'album-card-context-menu' ? menu : null) },
  });
  const buttons = [{ dataset: {} }, { dataset: {} }, { dataset: {} }];
  context.state.modalReleases = [
    { key: 'original', tabLabel: 'Original' },
    { key: 'remaster', tabLabel: 'Remastered' },
    { key: 'duplicate', tabLabel: 'Duplicate' },
  ];
  context.state.modalReleaseIndex = 0;
  const tablist = { querySelectorAll: () => buttons, querySelector: () => null, addEventListener() {} };
  context.mountInPageTabs = () => {};
  context.renderTrackModalTabs({ tabs: { hidden: true, innerHTML: '', querySelector: () => tablist } });
  assert.deepEqual(buttons.map((button) => button.dataset.versionContextKey), [undefined, 'remaster', 'duplicate']);

  context.showVersionContextMenu('remaster', 40, 60);
  assert.equal(menu.hidden, false);
  assert.equal(menu.dataset.albumKey, 'remaster');
  assert.match(menu.innerHTML, /class="album-card-context-menu-item" data-album-card-action="separate-release" data-separate-release-key="remaster">Separate release</);
  context.hideVersionContextMenu();
  assert.equal(menu.hidden, true);

  context.ignoreAlbumVersion = async (key) => calls.push(['ignore', key]);
  context.unmarkAlbumVersion = async (key) => calls.push(['unmark', key]);
  context.state.view.manual_version_links = { linked: 'original' };
  await context.separateAlbumRelease('remaster');
  await context.separateAlbumRelease('linked');
  assert.deepEqual(calls, [['ignore', 'remaster'], ['unmark', 'linked']], 'automatic versions become a version rule; manual links are unmarked');
});

test('release candidates remain symmetric when the gallery only contains Helloween 1985', () => {
  const ep = { key: 'helloween::helloween::year::1985', name: 'Helloween', album_artist: 'Helloween', year: 1985, preview_only: true };
  const studio = { key: 'helloween::helloween::year::2021', name: 'Helloween', album_artist: 'Helloween', year: 2021, preview_only: true };
  const context = loadHelper([ep]);
  const candidates = [ep, studio];
  const fromEp = context.getAlbumReleaseSet({ ...ep, release_candidates: candidates });
  const fromStudio = context.getAlbumReleaseSet({ ...studio, release_candidates: candidates });
  const expected = [ep.key, studio.key];
  assert.deepEqual(Array.from(fromEp.releases, release => release.key), expected);
  assert.deepEqual(Array.from(fromStudio.releases, release => release.key), expected);
  assert.equal(fromEp.selectedIndex, 0);
  assert.equal(fromStudio.selectedIndex, 1);
});


test('release base title fixtures match the server candidate contract', () => {
  const context = loadHelper([]);
  const vectors = JSON.parse(fs.readFileSync(path.join(__dirname, '..', '..', 'fixtures', 'album-release-base-titles.json'), 'utf8'));
  vectors.forEach(([title, expected]) => assert.equal(context.normalizeAlbumBaseName(title), expected, title));
});

test('authoritative release candidates preserve ignore and manual-family rules outside the gallery', () => {
  const original = { key: 'artist::original', name: 'Album', album_artist: 'Artist', year: 2000 };
  const edition = { key: 'artist::deluxe', name: 'Album (Deluxe Edition)', album_artist: 'Artist', year: 2020 };
  const manual = { key: 'other::bonus', name: 'Different Title', album_artist: 'Other', year: 2021 };
  const context = loadHelper([]);
  context.state.view.ignored_version_keys = [edition.key];
  context.state.view.manual_version_links = { [manual.key]: original.key };
  const result = context.getAlbumReleaseSet({ ...original, release_candidates: [original, edition, manual] });
  assert.deepEqual(Array.from(result.releases, release => release.key), [original.key, manual.key]);
  const ignored = context.getAlbumReleaseSet({ ...edition, release_candidates: [original, edition, manual] });
  assert.deepEqual(Array.from(ignored.releases, release => release.key), [edition.key]);
});

test('details rule snapshot covers empty-shell opening until current rules arrive', () => {
  const original = { key: 'original', name: 'Album', album_artist: 'Artist', year: 2000 };
  const edition = { key: 'edition', name: 'Album (Deluxe Edition)', album_artist: 'Artist', year: 2020 };
  const bonus = { key: 'bonus', name: 'Bonus', album_artist: 'Other', year: 2021 };
  const album = { ...original, release_candidates: [original, edition, bonus],
    release_candidate_rules: { ignored_version_keys: [edition.key], manual_version_links: { [bonus.key]: original.key } } };
  const context = loadHelper([]);
  context.state.view.version_rules_loaded = { ignored: false, manual: false };
  assert.deepEqual(Array.from(context.getAlbumReleaseSet(album).releases, item => item.key), [original.key, bonus.key]);
  context.state.view.version_rules_loaded.manual = true;
  context.state.view.manual_version_links = {};
  assert.deepEqual(Array.from(context.getAlbumReleaseSet(album).releases, item => item.key), [original.key]);
  context.state.view.version_rules_loaded = { ignored: true, manual: true };
  context.state.view.ignored_version_keys = [];
  context.state.view.manual_version_links = {};
  assert.deepEqual(Array.from(context.getAlbumReleaseSet(album).releases, item => item.key), [original.key, edition.key]);
});

require('node:test')('same-name albums are versions only when the server found shared tracks (Helloween 1985 vs 2021)', () => {
  const candidates = [
    { key: 'helloween::1985', name: 'Helloween', album_artist: 'Helloween', year: 1985, shares_tracks: true },
    { key: 'helloween::2021', name: 'Helloween', album_artist: 'Helloween', year: 2021, shares_tracks: false },
    { key: 'helloween::2006', name: 'Helloween (Remastered 2006)', album_artist: 'Helloween', year: 2006, shares_tracks: true },
  ];
  const album = { ...candidates[0], release_candidates: candidates };
  const context = loadHelper(candidates);
  assert.deepEqual(Array.from(context.getAlbumReleaseSet(album).releases, (item) => item.key), ['helloween::1985', 'helloween::2006']);
  context.state.view.manual_version_links = { 'helloween::2021': 'helloween::1985' };
  assert.ok(Array.from(context.getAlbumReleaseSet(album).releases, (item) => item.key).includes('helloween::2021'), 'a manual link still groups');
});

test('Album Details hands each disc its private disc rating and the album rating to the track table', () => {
  let renderedConfig;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: '' } },
    document: { documentElement: { getAttribute: () => null } },
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(config) { renderedConfig = config; return '<div>table</div>'; },
  });

  context.buildTrackListHtml([
    { path: 'main.flac', title: 'Main', disc_number: 1, disc_number_raw: '1', track_number: 1 },
    { path: 'bonus.flac', title: 'Bonus', disc_number: null, disc_number_raw: '  Bonus   Disc/2', track_number: 1 },
  ], {
    album_preference: { rating: 5, disc_ratings: [{ disc_key: 'bonus disc', rating: 8 }] },
  });

  assert.equal(renderedConfig.albumRating, 5);
  assert.deepEqual(
    Array.from(renderedConfig.groups, (group) => [group.isBonus, group.discRating]),
    [[false, null], [true, 8]],
  );

  context.buildTrackListHtml([
    { path: 'bonus.flac', title: 'Bonus', disc_number: 2, disc_number_raw: 'Bonus Disc', track_number: 1 },
  ], { album_preference: { rating: null } });
  assert.equal(renderedConfig.albumRating, null);
  assert.deepEqual(Array.from(renderedConfig.groups, (group) => group.discRating), [null]);
});

test('disc rating keys normalize the disc tag the way the server stores them', () => {
  const { getTrackDiscRatingKey } = loadHelper([]);
  assert.equal(getTrackDiscRatingKey({ disc_number_raw: '02/03', disc_number: 2 }), '2');
  assert.equal(getTrackDiscRatingKey({ disc_number_raw: '  Bonus   DISC ' }), 'bonus disc');
  assert.equal(getTrackDiscRatingKey({ disc_number: 3 }), '3');
  assert.equal(getTrackDiscRatingKey({}), '');
});

test('Album Details matches a numbered second disc rating by its disc tag (All the Wars)', () => {
  let renderedConfig;
  const context = loadHelper([], {
    state: { player: { current: null }, view: { query: '' } },
    document: { documentElement: { getAttribute: () => null } },
    formatAlbumDuration: () => '',
    formatTrackDuration: () => '3:00',
    getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
    buildAlbumTrackTableHtml(config) { renderedConfig = config; return '<div>table</div>'; },
  });

  context.buildTrackListHtml([
    { path: 'wars-1.mp3', title: 'All the Wars', disc_number: 1, disc_number_raw: '1/2', track_number: 1 },
    { path: 'wars-2.mp3', title: 'Light Up Your Eyes', disc_number: 2, disc_number_raw: '2/2', track_number: 9 },
  ], { album_preference: { rating: 5, disc_ratings: [{ disc_key: '2', rating: 8 }] } });

  assert.equal(renderedConfig.albumRating, 5);
  assert.deepEqual(
    Array.from(renderedConfig.groups, (group) => [group.discLabel, group.discRating]),
    [['CD 1', null], ['CD 2', 8]],
  );
});

// MusicBrainz Delivery 2: the matched release decides where the main
// album ends; without that decision the local guess stays.
const MAIN_THEN_UNNAMED_BONUS = [
  { path: 'C:\Music\A\CD1\01.mp3', disc_number: 1, disc_number_raw: '1', track_number: 1, duration_seconds: 100 },
  { path: 'C:\Music\A\CD2\01.mp3', disc_number: 2, disc_number_raw: '2', track_number: 1, duration_seconds: 60 },
  { path: 'C:\Music\A\CD3\01.mp3', disc_number: 3, disc_number_raw: '3', track_number: 1, duration_seconds: 30 },
];

test('Album Details ends the main album after the disc MusicBrainz names', () => {
  const context = loadHelper([]);
  const grouped = context.groupAlbumTracks(MAIN_THEN_UNNAMED_BONUS, {
    musicbrainz_release: { last_main_disc_number: 2 },
  });
  assert.deepEqual(Array.from(grouped.groups, (group) => group.isBonus), [false, false, true]);
});

test('Album Details keeps the local guess without a MusicBrainz main-album end', () => {
  const context = loadHelper([]);
  for (const album of [null, {}, { musicbrainz_release: { last_main_disc_number: null } }]) {
    const grouped = context.groupAlbumTracks(MAIN_THEN_UNNAMED_BONUS, album);
    assert.deepEqual(Array.from(grouped.groups, (group) => group.isBonus), [false, false, false]);
  }
});

test('A named Bonus disc MusicBrainz counts as main album stays main', () => {
  const context = loadHelper([]);
  const tracks = MAIN_THEN_UNNAMED_BONUS.slice(0, 2).map((track, index) => (
    index === 1 ? { ...track, disc_subtitle: 'Bonus' } : track));
  const grouped = context.groupAlbumTracks(tracks, { musicbrainz_release: { last_main_disc_number: 2 } });
  assert.deepEqual(Array.from(grouped.groups, (group) => group.isBonus), [false, false]);
});

// Request-capture contract (tests/ci/bounded-interactions.json): confirming a missing album's
// removal posts once, then refreshes the current view once through the real fetchAndRender.
const { assertRequestOwnership } = require('../helpers/bounded-interaction-counter');
const { createGalleryRefreshContext, useRealViewUrls } = require('../helpers/gallery-refresh-context');
const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');

test('request capture: missing album removal posts once and refreshes its own view once', async () => {
  const id = 'js:runtime/tag-editor-and-optimistic-updates.js#confirmMissingAlbumRemoval';
  const album = { key: 'missing', inventory_status: 'missing', allowed_actions: { 'library.inventory.manage': true } };
  await measureInteractionContract(id, {
    setup(albums) {
      const { context } = createGalleryRefreshContext();
      useRealViewUrls(context);
      vm.runInContext(fs.readFileSync(helperPath, 'utf8'), context, { filename: helperPath });
      const session = { albums, context };
      session.capture = createRequestCapture(url => (url.startsWith('/api/')
        ? jsonResponse({ removed_album_key: 'missing' }, { status: session.removalStatus })
        : jsonResponse({ artist_groups: [], payload_tier: 'full' })));
      context.fetch = session.capture.fetch;
      context.showAppConfirmDialog = async () => session.accepted;
      return session;
    },
    async act(session) {
      const { albums, capture, context } = session;
      const before = capture.requests.length;
      Object.assign(session, { removalStatus: 200, accepted: true });
      const remove = async (view) => {
        context.state.busy = false;
        context.state.view = {
          ...view,
          artist_groups: [{ artist: 'Owner', albums: [album, ...Array.from({ length: albums }, (_, index) => ({ key: `kept-${index}` }))] }],
        };
        return context.confirmMissingAlbumRemoval(album);
      };
      assert.equal(await remove({}), true);
      assert.equal(await remove({ selected_artist: 'Owner' }), true);
      session.removalStatus = 409;
      assert.equal(await remove({ selected_artist: 'Owner' }), false);
      session.accepted = false;
      assert.equal(await remove({ selected_artist: 'Owner' }), false);
      const requests = capture.requests.slice(before).map(({ url, options }) => ({ url, method: options.method }));
      const shape = requests.map(({ url }) => [new URL(url, 'http://localhost').pathname, new URL(url, 'http://localhost').searchParams.get('artist')]);
      assert.deepEqual(shape, [
        ['/api/library/albums/missing/confirm-removal', null], ['/home-data', null],
        ['/api/library/albums/missing/confirm-removal', null], ['/view-data', 'Owner'],
        ['/api/library/albums/missing/confirm-removal', null], ['/view-data', 'Owner'],
      ]);
      assertRequestOwnership([requests[1].url], { allowed: ['/home-data'], forbidden: ['/view-data'] }, 'Home refresh');
      return { requests };
    },
  });
});

test('request capture: a missing album refresh reloads its own view once, or the pending view once', async () => {
  const id = 'js:runtime/tag-editor-and-optimistic-updates.js#refreshMissingAlbumView';
  const album = { key: 'missing', inventory_status: 'missing' };
  await measureInteractionContract(id, {
    setup(albums) {
      const { context } = createGalleryRefreshContext();
      useRealViewUrls(context);
      vm.runInContext(fs.readFileSync(helperPath, 'utf8'), context, { filename: helperPath });
      const capture = createRequestCapture(() => jsonResponse({ artist_groups: [], payload_tier: 'full' }));
      context.fetch = capture.fetch;
      return { albums, capture, context };
    },
    async act({ albums, capture, context }) {
      const before = capture.requests.length;
      context.state.busy = false;
      context.state.view = {
        artist_groups: [{ artist: 'Synthetic Artist', albums: [album, ...Array.from({ length: albums }, (_, index) => ({ key: `kept-${index}` }))] }],
      };
      await context.refreshMissingAlbumView(album, 'missing', null);
      await context.refreshMissingAlbumView(album, 'missing', { url: '/view-data?artist=Synthetic+Artist', push: false });
      const requests = capture.requests.slice(before).map(({ url, options }) => ({ url, method: options.method }));
      const shape = requests.map(({ url }) => [new URL(url, 'http://localhost').pathname, new URL(url, 'http://localhost').searchParams.get('artist')]);
      assert.deepEqual(shape, [['/home-data', null], ['/view-data', 'Synthetic Artist']]);
      return { requests };
    },
  });
});

// Owner (relayed 2026-11-22), case 59: a Re-scan that starts the background search says so, and a search
// that ends without the album says how to bring it back. The search result is polled about every 1.5 s, at
// most 30 s; a timeout frees the button with no extra toast.
const RESCAN_SEARCHING = 'Album is not found. Searching your library folders for it...';
const RESCAN_NOT_FOUND = 'Album must have been deleted or moved out of the library. '
  + 'Add it back to one of the library paths to see it in the app';

function loadMissingAlbumRescan(answers) {
  const toasts = [];
  const requests = [];
  const delays = [];
  const refreshed = [];
  const context = vm.createContext({
    URL,
    encodeURIComponent,
    getTrackModalAlbumRequestKey: album => album.key,
    showToast: (message, tone) => toasts.push([message, tone]),
    scheduleBrowserTimeout: (callback, delay) => { delays.push(delay); Promise.resolve().then(callback); return delays.length; },
    fetch: async (url, options = {}) => {
      requests.push([options.method || 'GET', String(url)]);
      const [status, payload] = answers.shift();
      return { ok: status < 400, status, json: async () => payload };
    },
  });
  vm.runInContext(helperSource, context);
  // After the helper loads: its own declarations of these two would replace stubs given before it.
  context.getPendingMissingAlbumRefreshRequest = () => null;
  context.refreshMissingAlbumView = async (_album, key) => { refreshed.push(key); };
  const button = { disabled: false, isConnected: true, setAttribute() {}, removeAttribute() {} };
  return { context, toasts, requests, delays, refreshed, button };
}

for (const [reason, message] of [
  ['deleted', RESCAN_NOT_FOUND],
  [undefined, RESCAN_NOT_FOUND],
  ['unreachable', 'Still missing: its drive or network share cannot be reached.'],
]) {
  test(`a Re-scan that searches in the background says so, polls, then shows ${reason || 'not found'}`, async () => {
    const page = loadMissingAlbumRescan([
      [200, { ok: true, status: 'searching' }],
      [200, { ok: true, status: 'searching' }],
      [200, { ok: true, status: 'missing', ...(reason ? { reason } : {}) }],
    ]);

    const restored = await page.context.rescanMissingAlbum({ key: 'a/b', inventory_status: 'missing' }, page.button);

    assert.equal(restored, false);
    assert.deepEqual(page.toasts, [[RESCAN_SEARCHING, 'info'], [message, 'info']]);
    assert.deepEqual(page.requests, [
      ['POST', '/api/library/albums/a%2Fb/rescan'], ['GET', '/api/library/albums/a%2Fb/rescan'],
      ['GET', '/api/library/albums/a%2Fb/rescan'],
    ]);
    assert.deepEqual(page.delays, [1500, 1500]);
    assert.deepEqual(page.refreshed, ['a/b'], 'the view refreshes once, when the search has its answer');
    assert.equal(page.button.disabled, false);
  });
}

test('a background search that finds the album restores it with the existing message', async () => {
  const page = loadMissingAlbumRescan([
    [200, { ok: true, status: 'searching' }],
    [200, { ok: true, status: 'moved' }],
  ]);

  assert.equal(await page.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, page.button), true);
  assert.deepEqual(page.toasts, [[RESCAN_SEARCHING, 'info'], ['Album found in its new folder and restored.', 'success']]);
});

test('a background search still running after 30 s frees the button with no further toast', async () => {
  const page = loadMissingAlbumRescan(Array.from({ length: 40 }, () => [200, { ok: true, status: 'searching' }]));

  assert.equal(await page.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, page.button), false);
  assert.deepEqual(page.toasts, [[RESCAN_SEARCHING, 'info']]);
  assert.equal(page.delays.length, 20, 'about every 1.5 s, at most 30 s');
  assert.equal(page.requests.length, 21, 'the POST and twenty polls');
  assert.deepEqual(page.refreshed, []);
  assert.equal(page.button.disabled, false);
});

test('a Re-scan answered at once keeps its messages; a failed one says it could not re-scan', async () => {
  const deleted = loadMissingAlbumRescan([[200, { ok: true, status: 'missing', reason: 'deleted' }]]);
  await deleted.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, deleted.button);
  assert.deepEqual(deleted.toasts, [[RESCAN_NOT_FOUND, 'info']]);
  assert.deepEqual(deleted.delays, [], 'no poll without a background search');

  const restored = loadMissingAlbumRescan([[200, { ok: true, status: 'restored' }]]);
  await restored.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, restored.button);
  assert.deepEqual(restored.toasts, [['Album found and restored.', 'success']]);

  const failed = loadMissingAlbumRescan([[500, { ok: false }]]);
  await failed.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, failed.button);
  assert.deepEqual(failed.toasts, [['Unable to re-scan this album.', 'error']]);
});

// Owner (2026-11-24): Re-scan from a missing alert answers in that alert, for every outcome; a toast only
// carries an answer that no alert shows (Album Details closed during the search).
for (const [answer, message, tone] of [
  [{ status: 'missing', reason: 'deleted' }, RESCAN_NOT_FOUND, 'info'],
  [{ status: 'missing', reason: 'unreachable' }, 'Still missing: its drive or network share cannot be reached.', 'info'],
  [{ status: 'restored' }, 'Album found and restored.', 'success'],
]) {
  test(`a Re-scan from the missing alert shows its search and then "${message}" in the alert`, async () => {
    const page = loadMissingAlbumRescan([[200, { ok: true, status: 'searching' }], [200, { ok: true, ...answer }]]);
    const alertMessage = { textContent: 'The files of this album were deleted from disk. Its library entry is still saved.' };
    page.button.closest = selector => (selector === '.on-page-alert'
      ? { querySelector: inner => (inner === '.on-page-alert__message' ? alertMessage : null) } : null);
    const seenDuringSearch = [];
    page.context.scheduleBrowserTimeout = (callback) => {
      seenDuringSearch.push(alertMessage.textContent, page.context.getMissingAlbumRescanResult('a')?.message);
      Promise.resolve().then(callback);
    };
    let rendered = [];
    page.context.document = { querySelectorAll: selector => (selector === '.missing-album-rescan-result' ? rendered : []) };
    page.context.refreshMissingAlbumView = async () => {
      const result = page.context.getMissingAlbumRescanResult('a');
      rendered = result ? [{ checkVisibility: () => true, result: [result.message, result.tone] }] : [];
    };

    await page.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, page.button);

    assert.deepEqual(seenDuringSearch, [RESCAN_SEARCHING, RESCAN_SEARCHING]);
    assert.deepEqual(rendered.map(node => node.result), [[message, tone]], 'the refreshed alert carries the answer');
    assert.deepEqual(page.toasts, [], 'no toast while an alert shows the answer');
    assert.equal(page.context.getMissingAlbumRescanResult('other'), null);
    page.context.clearMissingAlbumRescanResult();
    assert.equal(page.context.getMissingAlbumRescanResult('a'), null);
  });
}

test('a Re-scan answer no alert shows falls back to a toast; a failure shows in the alert', async () => {
  const closed = loadMissingAlbumRescan([[200, { ok: true, status: 'missing', reason: 'deleted' }]]);
  closed.context.document = { querySelectorAll: () => [] };
  await closed.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, closed.button);
  assert.deepEqual(closed.toasts, [[RESCAN_NOT_FOUND, 'info']]);

  const failed = loadMissingAlbumRescan([[500, { ok: false }]]);
  const alertMessage = { textContent: '' };
  failed.button.closest = () => ({ querySelector: () => alertMessage });
  await failed.context.rescanMissingAlbum({ key: 'a', inventory_status: 'missing' }, failed.button);
  assert.equal(alertMessage.textContent, 'Unable to re-scan this album.');
  assert.deepEqual(failed.toasts, []);
});

// Review fix (release 0.12.0): a second Re-scan of the same album while one runs (a render re-enabled its
// button) sends nothing; the album can be re-scanned again once the first ends.
test('a Re-scan of an album whose Re-scan is still running does nothing', async () => {
  const page = loadMissingAlbumRescan([
    [200, { ok: true, status: 'missing', reason: 'deleted' }],
    [200, { ok: true, status: 'restored' }],
  ]);
  const album = { key: 'a', inventory_status: 'missing' };
  // A render during the Re-scan drew its button disabled and busy.
  const attributes = { 'aria-disabled': 'true', 'aria-busy': 'true' };
  const rendered = { disabled: true, isConnected: true, removeAttribute: (name) => { delete attributes[name]; } };
  page.context.document = { querySelectorAll: (selector) => (selector.includes('aria-busy') ? [rendered] : []) };
  const first = page.context.rescanMissingAlbum(album, page.button);
  assert.equal(page.context.isMissingAlbumRescanRunning('a'), true);
  assert.equal(await page.context.rescanMissingAlbum(album, { ...page.button }), false);
  await first;
  assert.equal(page.requests.length, 1, 'only the first Re-scan was sent');
  assert.equal(page.context.isMissingAlbumRescanRunning('a'), false);
  assert.deepEqual([rendered.disabled, attributes], [false, {}], 'the rendered button is usable again');
  assert.equal(await page.context.rescanMissingAlbum(album, page.button), true);
});

// Owner (2026-11-23): a save whose files are written is saved. A "finishing" answer keeps the edit on screen and
// hands it to the pending-edit store, so a reload or another tab still shows it until the library holds it.
test('a save answered "finishing" keeps the edit and hands it to the pending-edit store', async () => {
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Song.flac';
  const album = { key: 'artist::album::2000', name: 'Album', album_artist: 'Artist', tracks: [{ path: trackPath, title: 'Song' }] };
  const added = [];
  const alerts = [];
  const closedModal = { hidden: true };
  const context = loadHelper([album], {
    window: { AlbumHavenPendingTagEdits: { addFinishing: (entry) => added.push(entry), add: () => assert.fail('resend queue used') } },
    crypto: { randomUUID: () => '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b' },
    document: { body: { classList: { add() {}, remove() {} } }, getElementById() { return closedModal; } },
    getTagEditConfirmElements() { return { overlay: closedModal }; },
    getTagEditorElements() { return { overlay: closedModal }; },
    buildChangedTagEditorUpdates() { return { [trackPath]: { title: 'Renamed Song' } }; },
    buildOptimisticUpdatedAlbumsFromEdits() { return [album]; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    applyUpdatedAlbumsToCurrentView() { return [album]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    scheduleTagEditSaveTaskWatch() {},
    showRepairAlert(...args) { alerts.push(args); },
    async prependUtilityLogHistoryEntry() {},
    async fetch() {
      return { ok: true, status: 202, async json() { return { ok: true, save_task_id: 'task-1', save_task_status: 'finishing' }; } };
    },
  });
  context.state.ui = { viewStateRevision: 7 };
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.equal(added.length, 1, 'the finishing save was not kept for reloads and other tabs');
  assert.equal(added[0].id, '8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b');
  assert.deepEqual(JSON.parse(JSON.stringify(added[0].payload.updates)), { [trackPath]: { title: 'Renamed Song' } });
  assert.ok(!alerts.some(([, variant]) => variant === 'error'), 'a finishing save was reported as failed');
});

test('release tab names keep ordinals lower case after their digits (owner, 2026-11-25)', () => {
  const context = loadHelper([]);
  assert.equal(context.titleCaseReleaseText('20th anniversary edition remix - 2018'), '20th Anniversary Edition Remix - 2018');
  assert.equal(context.titleCaseReleaseText('1st press, 2nd edition, 3rd mix, 4th cut'), '1st Press, 2nd Edition, 3rd Mix, 4th Cut');
  assert.equal(context.titleCaseReleaseText('2005 remaster'), '2005 Remaster');
});

// FTC-TAGS-052: the Album Details edit gave its album a new Album Artist, and the tree, asked after the cards had
// indexed the save's own album under its new key, took that album for one the library already had.
test('Save changes the Artist Tree before the cards index the save\'s own albums', async () => {
  const trackPath = 'C:\Music\Quillmere\North Shore\01 - Harbor.flac';
  const album = { key: 'quillmere::north shore', name: 'North Shore', album_artist: 'Quillmere',
    tracks: [{ path: trackPath, album: 'North Shore', artist: 'Quillmere' }] };
  const closedModal = { hidden: true };
  const order = [];
  const context = loadHelper([album], {
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById() { return closedModal; },
    },
    getTagEditConfirmElements() { return { overlay: { hidden: false } }; },
    getTagEditorElements() { return { overlay: { hidden: false } }; },
    buildChangedTagEditorUpdates() { return { [trackPath]: { album_artist: 'Quillmere Collective' } }; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    buildOptimisticUpdatedAlbumsFromEdits() { return [{ ...album, key: 'quillmere collective::north shore' }]; },
    applyTagEditToArtistTree() { order.push('tree'); return 0; },
    applyUpdatedAlbumsToCurrentView() { order.push('cards'); return []; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    applyViewPayload() {},
    renderTrackModalRelease() {},
    watchSaveTask() {},
    escapeHtml(value) { return String(value); },
    showRepairAlert() {},
    async fetch() { return { ok: true, async json() { return { ok: true, updated_albums: [] }; } }; },
  });
  context.state.tagEditor = { album, tracks: album.tracks, values: { [trackPath]: { album_artist: 'Quillmere Collective' } } };

  await context.confirmManualTagEdit();

  assert.deepEqual(order.slice(0, 2), ['tree', 'cards']);
});

// FTC-TAGS-052 (owner, 2026-12-17): the tree read after the server answered the save already counts its album;
// given the save's change again it showed the new artist with 2 albums until the save flow ended.
test('a tree the server sends after it holds the save does not count the save again', async () => {
  const trackPath = 'C:\Music\Quillmere\North Shore\01 - Harbor.flac';
  const album = { key: 'quillmere::north shore', name: 'North Shore', album_artist: 'Quillmere',
    track_paths: [trackPath], tracks: [{ path: trackPath, album: 'North Shore', artist: 'Quillmere' }] };
  const moved = { ...album, key: 'quillmere collective::north shore', album_artist: 'Quillmere Collective',
    tracks: [{ path: trackPath, album: 'North Shore', artist: 'Quillmere Collective' }] };
  const closedModal = { hidden: true };
  const counts = [];
  const readCount = () => context.state.view.artists_sidebar
    .find((entry) => entry.artist === 'Quillmere Collective')?.count ?? 0;
  const context = loadHelper([album], {
    document: { body: { classList: { add() {}, remove() {} } }, getElementById() { return closedModal; } },
    getTagEditConfirmElements() { return { overlay: { hidden: false } }; },
    getTagEditorElements() { return { overlay: { hidden: false } }; },
    buildChangedTagEditorUpdates() { return { [trackPath]: { artist: 'Quillmere Collective', album_artist: 'Quillmere Collective' } }; },
    deepCloneJson(value) { return JSON.parse(JSON.stringify(value)); },
    buildOptimisticUpdatedAlbumsFromEdits() { return [moved]; },
    getAlbumTrackPaths: (card) => new Set(card?.track_paths || []),
    applyUpdatedAlbumsToCurrentView() { return [moved]; },
    updateOpenTrackModalAfterTagEdit() {},
    renderView() {},
    showRepairAlert() {},
    // The save's own refresh: the tree the server sends meanwhile was read after it committed.
    async watchSaveTask() {
      context.state.view.artists_sidebar = context.withPendingArtistTreeEdits([
        { artist: 'Quillmere', artist_display: 'Quillmere', count: 1 },
        { artist: 'Quillmere Collective', artist_display: 'Quillmere Collective', count: 1 },
      ]);
      counts.push(readCount());
    },
    async fetch() {
      return { ok: true, async json() { return { ok: true, updated_albums: [moved], requires_view_refresh: true }; } };
    },
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'optimistic-artist-tree.js'), 'utf8'), context);
  context.state.view.artists_sidebar = [{ artist: 'Quillmere', artist_display: 'Quillmere', count: 2 }];
  context.state.tagEditor = { album, tracks: album.tracks, values: {} };

  await context.confirmManualTagEdit();

  assert.deepEqual(counts, [1], 'the tree read after the save was acknowledged counted the album twice');
  assert.equal(readCount(), 1);
});
