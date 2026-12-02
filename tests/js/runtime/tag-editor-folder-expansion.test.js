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
    state: {},
    document: { getElementById: () => null },
    getTagEditorElements: () => ({ overlay: { hidden: false } }),
    buildMissingAlbumMarkHtml: () => '<span class="missing-mark"></span>',
    getTrackFileName: (track) => String(track?.file_name || ''),
    showRepairAlert() {},
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

test('tag editor shows folder path beside artwork and provides an icon-only folder action', () => {
  const template = fs.readFileSync(
    path.join(root, 'music_app', 'templates', 'partials', 'primary-modals.html'),
    'utf8',
  );
  const css = fs.readFileSync(
    path.join(root, 'music_app', 'static', 'css', 'runtime', 'utilities.css'),
    'utf8',
  );

  assert.match(template, /data-load-tag-editor-folder="1"/);
  assert.match(template, /aria-label="Load all files from this folder"/);
  assert.match(template, /data-load-tag-editor-folder="1"[^>]*>\s*<svg[\s\S]*?<\/svg>\s*<\/button>/);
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

  // Without a real location the label stays empty: a reference never reads as a folder.
  context.state.tagEditor.tracks = tracks.map(({ display_path: _location, ...track }) => track);
  context.renderTagEditorArtwork(['TrackReference00000001', 'TrackReference00000002']);
  assert.match(artwork.innerHTML, /class="tag-editor-folder-path" title=""><\/div>/);
  assert.match(artwork.innerHTML, /alt="Artwork for 02 - Two\.mp3"|tag-editor-artwork-placeholder/);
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
