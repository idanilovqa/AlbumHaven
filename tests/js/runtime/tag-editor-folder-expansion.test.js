const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '..', '..', '..');
const helperPath = path.join(
  root,
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-loaders-and-cover-lookup.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
// The app's own owner of cover addresses, not a stand-in.
const coverSource = fs.readFileSync(path.join(path.dirname(helperPath), 'modal-and-overlay-helpers.js'), 'utf8');
const coverAddressSource = [
  /const DISPLAY_COVER_MAX_SIZE = \d+;/,
  /function buildCoverUrl\([\s\S]*?\r?\n\}/,
  /function albumCoverUrlRevision\([\s\S]*?\r?\n\}/,
].map((pattern) => coverSource.match(pattern)[0]).join('\n');

function escapeHtml(value) {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function loadHelpers(overrides = {}) {
  const context = {
    escapeHtml,
    ButtonComponent: require(path.join(root, 'music_app', 'static', 'js', 'button-component.js')),
    state: {},
    document: { getElementById: () => null },
    getTagEditorElements: () => ({ overlay: { hidden: false } }),
    buildMissingAlbumMarkHtml: () => '<span class="missing-mark"></span>',
    getTrackFileName: (track) => String(track?.file_name || ''),
    getTrackFileType: (track) => String(track?.file_format || '').trim().toUpperCase(),
    showRepairAlert() {},
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(`const coverSessionVersionTokens = new Map();\n${coverAddressSource}`, context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

test('tag editor shows folder path beside artwork with its open-folder action', () => {
  const template = fs.readFileSync(
    path.join(root, 'music_app', 'templates', 'partials', 'primary-modals.html'),
    'utf8',
  );
  const css = fs.readFileSync(
    path.join(root, 'music_app', 'static', 'css', 'runtime', 'utilities.css'),
    'utf8',
  );

  assert.doesNotMatch(template, /data-load-tag-editor-folder/, 'the load action is rendered under the folder path, not in the track footer');
  assert.match(css, /\.tag-editor-artwork\s*\{[^}]*display:\s*flex/s);
  assert.match(css, /\.tag-editor-folder-path\s*\{/);

  // Tracks are named by opaque references; only an actor who may read paths gets `display_path`.
  const tracks = [
    { path: 'TrackReference00000001', file_name: '01 - One.mp3', display_path: 'C:\\Music\\Album\\01 - One.mp3' },
    { path: 'TrackReference00000002', file_name: '02 - Two.mp3', display_path: 'C:\\Music\\Album\\02 - Two.mp3' },
  ];
  const artwork = { innerHTML: '' };
  const context = loadHelpers({
    state: { tagEditor: { anchorPath: 'TrackReference00000002', album: {}, tracks } },
    getTagEditorElements: () => ({ artwork }),
  });

  context.renderTagEditorArtwork(['TrackReference00000001', 'TrackReference00000002']);
  assert.match(artwork.innerHTML, /class="tag-editor-folder-path"/);
  assert.match(artwork.innerHTML, />C:\\Music\\Album<\/div>/);
  assert.match(artwork.innerHTML, /tag-editor-folder-path[^>]*>[^<]*<\/div><\/div><button[^>]*class="[^"]*action-button[^"]*tag-editor-open-folder"[^>]*aria-label="Open this folder in File Explorer"/);
  // The action names the focused track by its reference; the open-location route resolves it to the folder.
  assert.match(artwork.innerHTML, /data-open-tag-editor-folder="TrackReference00000002"/);
  assert.doesNotMatch(artwork.innerHTML, / disabled/);
  assert.match(artwork.innerHTML, /<button[^>]*class="[^"]*action-button--bare[^"]*tag-editor-open-folder/, 'UI-6: the folder button has no outline');

  // Without a real location the label stays empty: a reference never reads as a folder.
  context.state.tagEditor.tracks = tracks.map(({ display_path: _location, ...track }) => track);
  context.renderTagEditorArtwork(['TrackReference00000001', 'TrackReference00000002']);
  assert.match(artwork.innerHTML, /class="tag-editor-folder-path" title=""><\/div>/);
  assert.match(artwork.innerHTML, /alt="Artwork for 02 - Two\.mp3"|tag-editor-artwork-placeholder/);

  // UI-6 (owner, 11-08 evening): a client that cannot open folders sees the path without any folder button.
  context.window = { AlbumHavenCapabilities: { allows: () => false } };
  context.renderTagEditorArtwork(['C:\\Music\\Album\\01 - One.mp3']);
  assert.match(artwork.innerHTML, /tag-editor-folder-path/);
  assert.doesNotMatch(artwork.innerHTML, /tag-editor-open-folder|data-open-tag-editor-folder/);
});

test('the small artwork beside the folder asks for the cover at display size, at the address the album already shows', () => {
  const artwork = { innerHTML: '' };
  const album = { cover_ref: 'AlbumCover', cover_revision: 'rev-1' };
  const tracks = [
    { path: 'one', file_name: 'one.mp3' },
    { path: 'two', file_name: 'two.mp3', cover_ref: 'TrackCover', cover_revision: 'rev-2' },
    { path: 'three', file_name: 'three.mp3', cover_ref: 'AlbumCover', cover_revision: 'older' },
  ];
  const context = loadHelpers({
    state: { coverRefreshTokens: {}, tagEditor: { anchorPath: 'one', album, tracks } },
    getTagEditorElements: () => ({ artwork }),
  });
  const draw = (selected) => {
    context.state.tagEditor.anchorPath = selected;
    context.renderTagEditorArtwork([selected]);
  };
  const shown = (selected) => {
    draw(selected);
    return artwork.innerHTML.match(/<img src="([^"]*)"/)[1].replaceAll('&amp;', '&');
  };
  assert.equal(shown('one'), '/cover/AlbumCover?size=480&v=rev-1');
  assert.equal(shown('two'), '/cover/TrackCover?size=480&v=rev-2');
  assert.equal(shown('three'), '/cover/AlbumCover?size=480&v=rev-1', 'a track with the album cover uses the album address');

  context.state.coverRefreshTokens.AlbumCover = 'just-saved';
  assert.equal(shown('one'), '/cover/AlbumCover?size=480&v=just-saved', 'a cover saved a moment ago is shown at once');

  album.cover_ref = '';
  draw('one');
  assert.match(artwork.innerHTML, /tag-editor-artwork-placeholder/);
  assert.doesNotMatch(artwork.innerHTML, /<img/);
});

test('the Edit Tags open-folder action opens the focused track folder through the shared location route', () => {
  const source = fs.readFileSync(path.join(root, 'music_app', 'static', 'js', 'runtime', 'bootstrap-utility-event-handlers.js'), 'utf8');
  assert.match(source, /closest\('\[data-open-tag-editor-folder\]'\)[\s\S]*?openAlbumInExplorer\(\{ name: '', tracks: \[\{ path: trackPath \}\] \}\)/);

});

test('a CUE track shows the image it plays beside the artwork', () => {
  // Owner 2026-11-17: the path beside the artbox was empty for CUE tracks (they have no file of their own).
  // Owner 2026-12-05: it showed an opaque reference where the image's name belongs.
  const artwork = { innerHTML: '' };
  const tagEditor = {
    anchorPath: 'cue:two',
    album: { cover_ref: 'album-cover' },
    tracks: [
      { cue_segment_ref: 'cue:one', cue_structure: { media_file_name: 'image.flac' } },
      { cue_segment_ref: 'cue:two', cue_structure: { media_file_name: 'image.flac' } },
    ],
  };
  const context = loadHelpers({ state: { coverRefreshTokens: {}, tagEditor }, getTagEditorElements: () => ({ artwork }) });

  context.renderTagEditorArtwork(['cue:one', 'cue:two']);
  assert.match(artwork.innerHTML, /<img src="\/cover\/album-cover\?size=480&amp;v=[^"]+"/);
  assert.match(artwork.innerHTML, /<div class="tag-editor-folder-path" title="image\.flac">image\.flac<\/div>/);
  assert.doesNotMatch(artwork.innerHTML, /data-open-tag-editor-folder/, 'a CUE identity is no folder to open');

  tagEditor.tracks[1].cue_structure = { media_path: 'xF6AkLzaSWqZIsAOfkP9dg' };
  context.renderTagEditorArtwork(['cue:one', 'cue:two']);
  assert.match(artwork.innerHTML, />No image<\/div>/);
  assert.doesNotMatch(artwork.innerHTML, /xF6AkLzaSWqZIsAOfkP9dg/);
});

test('loading folder files preserves selection and pending values while deduplicating paths', async () => {
  const requests = [];
  const button = {
    disabled: false,
    attributes: new Map(),
    setAttribute(name, value) { this.attributes.set(name, value); },
    removeAttribute(name) { this.attributes.delete(name); },
  };
  const existingPath = 'C:\\Music\\Album\\01 - One.mp3';
  const newPath = 'C:\\Music\\Album\\02 - Two.mp3';
  const tagEditor = {
    album: { key: 'artist::album', name: 'Album' },
    tracks: [{ path: existingPath, title: 'One' }],
    selectedPaths: [existingPath],
    anchorPath: existingPath,
    values: { [existingPath]: { title: 'Pending title' } },
  };
  const context = loadHelpers({
    state: { tagEditor },
    document: { getElementById: () => button },
    getTagEditorElements: () => ({ overlay: { hidden: false } }),
    fetch: async (url, options) => {
      requests.push({ url, options });
      return {
        ok: true,
        async json() {
          return {
            ok: true,
            folder_path: 'C:\\Music\\Album',
            tracks: [
              { path: existingPath, title: 'One from disk' },
              { path: newPath, title: 'Two' },
            ],
          };
        },
      };
    },
  });
  let renderCount = 0;
  context.renderTagEditor = () => { renderCount += 1; };

  await context.loadTagEditorFolderFiles();

  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/utilities/tag-editor/folder-files');
  const payload = JSON.parse(requests[0].options.body);
  assert.equal(payload.album.key, 'artist::album');
  assert.equal(payload.source_path, existingPath);
  assert.deepEqual(Array.from(tagEditor.selectedPaths), [existingPath]);
  assert.equal(tagEditor.anchorPath, existingPath);
  assert.equal(tagEditor.values[existingPath].title, 'Pending title');
  assert.equal(tagEditor.values[newPath].title, 'Two');
  assert.equal(tagEditor.tracks.length, 2);
  assert.equal(renderCount, 1);
  assert.equal(button.disabled, false);
  assert.equal(button.attributes.has('aria-busy'), false);
});

test('Load all tracks from the folder sits under the path only while the album folder has unloaded tracks', async () => {
  const artwork = { innerHTML: '' };
  const one = 'C:/Music/Album/CD2/01.mp3';
  const tagEditor = { album: { key: 'a::b' }, anchorPath: one, tracks: [{ path: one }], selectedPaths: [one], values: {} };
  const context = loadHelpers({
    state: { tagEditor },
    getTagEditorElements: () => ({ artwork, overlay: { hidden: false } }),
    getSelectedTagEditorPaths: () => [one],
    fetch: async (url, options) => ({ ok: true, async json() {
      assert.equal(JSON.parse(options.body).paths_only, true);
      return { ok: true, folder_path: 'C:/Music/Album', paths: ['C:/Music/Album/CD1/01.mp3', one] };
    } }),
  });
  context.renderTagEditorArtwork([one]);
  assert.doesNotMatch(artwork.innerHTML, /data-load-tag-editor-folder/, 'hidden until the app knows tracks are missing');
  await context.refreshTagEditorFolderCompleteness(tagEditor);
  assert.equal(tagEditor.folderHasUnloadedTracks, true, 'only CD2 is loaded, so CD1 is missing');
  assert.match(artwork.innerHTML, /class="tag-editor-folder-copy"><div class="tag-editor-folder-path"[^>]*>[^<]*<\/div><button[^>]*class="[^"]*tag-editor-folder-load[^"]*ui-text-link[^"]*"[^>]*data-load-tag-editor-folder="1"[^>]*><span class="ui-button__content">Load all tracks from the folder<\/span>/);
  const css = fs.readFileSync(
    path.join(root, 'music_app', 'static', 'css', 'runtime', 'utilities.css'),
    'utf8',
  );
  assert.match(
    css,
    /\.tag-editor-folder-load\.ui-button\s*\{[^}]*font-size:\s*0\.76rem[^}]*line-height:\s*1\.35[^}]*text-decoration-line:\s*underline/s,
    'the action matches the folder path line above it (acceptance correction 2026-11-14), not the larger Button default',
  );
  assert.match(
    css,
    /\.tag-editor-artwork img,[\s\S]*?\.tag-editor-artwork-placeholder\s*\{[^}]*width:\s*52px[^}]*height:\s*52px[^}]*aspect-ratio:\s*1\s*\/\s*1[^}]*flex:\s*0\s+0\s+52px/s,
    'the artbox remains square when folder copy needs more width',
  );
  const buttonCss = fs.readFileSync(path.join(root, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  assert.match(buttonCss, /\.ui-text-link,[\s\S]*border:\s*0;[\s\S]*background:\s*transparent;/);
  assert.match(buttonCss, /\.ui-text-link:is\(:hover, :focus-visible\):not\(:disabled\)[\s\S]*text-decoration-line:\s*underline/);
  assert.match(
    buttonCss,
    /\.ui-button\.ui-text-link,[\s\S]*height:\s*auto;[\s\S]*min-height:\s*0;/,
    'the shared text-link modifier removes Button geometry',
  );
  assert.match(
    buttonCss,
    /\.ui-button\.ui-text-link:is\(:hover, :active, :focus-visible\):not\(:disabled\)[\s\S]*border:\s*0;[\s\S]*background:\s*transparent;/,
    'Button hover and focus surfaces cannot repaint a text link',
  );

  tagEditor.tracks.push({ path: 'C:/Music/Album/CD1/01.mp3' });
  await context.refreshTagEditorFolderCompleteness(tagEditor);
  assert.equal(tagEditor.folderHasUnloadedTracks, false);
  assert.doesNotMatch(artwork.innerHTML, /data-load-tag-editor-folder/);
});

// Edit Tags names discs with the shared album disc rule (REC-005), owned by the tag-editor module.
function loadDiscNumberRule() {
  const sourcePath = path.join(root, 'music_app', 'static', 'js', 'runtime', 'tag-editor-and-optimistic-updates.js');
  const source = fs.readFileSync(sourcePath, 'utf8');
  const start = source.indexOf('function getPositiveAlbumTrackSortNumber');
  const helperEnd = source.indexOf('\n}', start) + 2;
  const ruleStart = source.indexOf('const ALBUM_TRACK_DISC_FOLDER_PATTERN');
  const end = source.indexOf('\n}', source.indexOf('function getAlbumTrackDiscNumber')) + 2;
  const context = vm.createContext({});
  vm.runInContext(`${source.slice(start, helperEnd)}\n${source.slice(ruleStart, end)}\nthis.getAlbumTrackDiscNumber = getAlbumTrackDiscNumber;\nthis.getAlbumTrackFolderName = getAlbumTrackFolderName;`, context);
  return { getAlbumTrackDiscNumber: context.getAlbumTrackDiscNumber, getAlbumTrackFolderName: context.getAlbumTrackFolderName };
}

test('loading the folder puts CD1 files before CD2 files and marks each file with its disc', async () => {
  // Tracks are named by opaque references; an actor who may read paths gets each real location.
  const cd2 = 'TrackReferenceCd2Late01';
  const cd1a = 'TrackReferenceCd1Early1';
  const cd1b = 'TrackReferenceCd1Middl2';
  const located = (reference, location, title) => ({ path: reference, title, file_name: location.split('/').pop(), display_path: location });
  const tagEditor = { album: { key: 'a::b' }, anchorPath: cd2, tracks: [located(cd2, 'C:/Music/Album/CD2/01 - Late.mp3')], selectedPaths: [cd2], values: {}, folderHasUnloadedTracks: true };
  const list = { innerHTML: '', setAttribute() {}, querySelectorAll: () => [] };
  const context = loadHelpers({
    state: { tagEditor },
    getTagEditorElements: () => ({ overlay: { hidden: false }, list, form: { querySelectorAll: () => [], querySelector: () => null }, artwork: { innerHTML: '' } }),
    getSelectedTagEditorPaths: () => [cd2],
    getTrackTagInitialValues: (track) => ({ title: track.title }),
    getFileTypeFromPath: () => 'MP3',
    ...loadDiscNumberRule(),
    syncTagEditorCollectionFields() {},
    syncTagEditorPendingChanges() {},
    fetch: async () => ({ ok: true, async json() {
      return { ok: true, folder_path: 'C:/Music/Album', tracks: [
        located(cd1a, 'C:/Music/Album/Disc 1/01 - Early.mp3', 'Early'),
        located(cd1b, 'C:/Music/Album/Disc 1/02 - Middle.mp3', 'Middle'),
        located(cd2, 'C:/Music/Album/CD2/01 - Late.mp3', 'Late'),
      ] };
    } }),
  });
  await context.loadTagEditorFolderFiles();
  assert.deepEqual(JSON.parse(JSON.stringify(tagEditor.tracks.map((track) => track.path))), [cd1a, cd1b, cd2]);
  assert.equal(tagEditor.folderHasUnloadedTracks, false);
  assert.match(list.innerHTML, /01 - Early\.mp3<\/span><span class="tag-editor-track-folder">CD 1<\/span>/);
  assert.match(list.innerHTML, /01 - Late\.mp3<\/span><span class="tag-editor-track-folder">CD 2<\/span>/);
  assert.doesNotMatch(list.innerHTML, /tag-editor-track-folder">C:/, 'the folder name, never its path');

  // Without a real location (an actor who may not read paths) a reference never reads as a folder.
  tagEditor.tracks = tagEditor.tracks.map(({ display_path: _location, ...track }) => track);
  context.renderTagEditor();
  assert.doesNotMatch(list.innerHTML, /tag-editor-track-folder/);
});
