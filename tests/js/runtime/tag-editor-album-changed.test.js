const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const read = (name) => fs.readFileSync(path.join(runtime, name), 'utf8');

// The editor's own check and reload, with the page around them stood in for: an album's details are whatever the
// library holds at the read, and each read is counted.
function editorWith(tracks, { hidden = false } = {}) {
  const source = read('tag-editor-and-optimistic-updates.js');
  const start = source.indexOf('const TAG_EDITOR_ALBUM_CHANGED_MESSAGE');
  const end = source.indexOf('function openTagEditor(');
  assert.ok(start > 0 && end > start, 'the editor has its check for an album changed under it');
  const ready = source.match(/function tagEditorReadyToSave\(\) \{[\s\S]*?\r?\n\}\r?\n/)?.[0];
  const refresh = read('gallery-refresh-and-status.js')
    .match(/function requestLibraryChangeViewRefresh\([\s\S]*?\r?\n\}\r?\n/)?.[0];
  assert.ok(ready && refresh);
  const page = { reads: [], renders: 0, opened: [], library: { tracks }, waiting: [] };
  const album = { album_key: 'album-1', id: 7, tracks };
  const context = vm.createContext({
    state: { tagEditor: { album, tracks, tracksMode: 'all', originCardKey: 'card-1' }, ui: {} },
    getTagEditorElements: () => ({ overlay: { hidden } }),
    getAlbumRequestKey: (shown) => shown.album_key,
    getTagEditorTrackIdentity: (track) => String(track.path),
    getTagEditorTracks: (shown) => shown.tracks,
    orderAlbumTracks: (list) => list,
    loadTrackModalAlbumDetails: (albumKey, options) => {
      page.reads.push([albumKey, options.albumId, options.canonicalRefresh]);
      return new Promise((resolve) => { page.waiting.push(() => resolve({ ...album, tracks: page.library.tracks })); });
    },
    renderTagEditor: () => { page.renders += 1; },
    openTagEditor: (shown, options) => { page.opened.push([shown.tracks.map((track) => track.path), options]); },
    syncTagEditorCollectionFields: () => true,
    showRepairAlert: () => {},
    pollStatusForLiveChange: () => {},
  });
  vm.runInContext(`${source.slice(start, end)}\n${ready}\n${refresh}`, context);
  page.context = context;
  page.editor = context.state.tagEditor;
  page.answer = async () => { page.waiting.shift()(); await new Promise((resolve) => { setImmediate(resolve); }); };
  return page;
}

const oneFile = [{ path: 'file-1' }];
const sheetSongs = [{ path: 'file-1::1' }, { path: 'file-1::2' }, { path: 'file-1::3' }];

test('an album whose one track became its sheet\'s songs under the open editor is told, with one read', async () => {
  const page = editorWith(oneFile);
  page.library.tracks = sheetSongs;
  page.context.requestLibraryChangeViewRefresh();
  assert.deepEqual(page.reads, [['album-1', 7, true]], 'a library change reads the open editor\'s album once');
  await page.answer();
  assert.deepEqual(page.editor.changedAlbum.tracks, sheetSongs);
  assert.equal(page.renders, 1, 'the editor draws its alert');
  assert.equal(page.context.tagEditorReadyToSave(), false, 'nothing is applied to tracks the album no longer holds');

  page.context.requestLibraryChangeViewRefresh();
  assert.equal(page.reads.length, 1, 'an editor already told asks no more');

  page.context.reloadChangedTagEditorAlbum();
  assert.equal(JSON.stringify(page.opened),
    JSON.stringify([[['file-1::1', 'file-1::2', 'file-1::3'], { tracksMode: 'all', originCardKey: 'card-1' }]]));
});

test('a library change that leaves the editor\'s tracks as they are tells nothing', async () => {
  const page = editorWith(oneFile);
  page.context.requestLibraryChangeViewRefresh();
  await page.answer();
  assert.equal(page.editor.changedAlbum, undefined);
  assert.equal(page.renders, 0);
  assert.equal(page.context.tagEditorReadyToSave(), true);
});

test('changes that come during the read cost one more read, whatever their number', async () => {
  const page = editorWith(oneFile);
  page.context.requestLibraryChangeViewRefresh();
  page.context.requestLibraryChangeViewRefresh();
  page.context.requestLibraryChangeViewRefresh();
  assert.equal(page.reads.length, 1);
  page.library.tracks = sheetSongs;
  await page.answer();
  assert.equal(page.reads.length, 1, 'the read that found the change is the last');
  assert.deepEqual(page.editor.changedAlbum.tracks, sheetSongs);

  const calm = editorWith(oneFile);
  calm.context.requestLibraryChangeViewRefresh();
  calm.context.requestLibraryChangeViewRefresh();
  calm.context.requestLibraryChangeViewRefresh();
  await calm.answer();
  assert.equal(calm.reads.length, 2);
  await calm.answer();
  assert.equal(calm.reads.length, 2);
});

test('a closed editor reads nothing after a library change', () => {
  const page = editorWith(oneFile, { hidden: true });
  page.context.requestLibraryChangeViewRefresh();
  assert.deepEqual(page.reads, []);
});

test('the changed album\'s alert is the shared alert with a Reload button, and Apply stays off', () => {
  const render = read('utility-loaders-and-cover-lookup.js');
  assert.match(render, /if \(state\.tagEditor\.changedAlbum\) \{\s*els\.cueAlert\.hidden = false;\s*els\.cueAlert\.innerHTML = buildOnPageAlertHtml\(\{\s*severity: 'warning',\s*message: TAG_EDITOR_ALBUM_CHANGED_MESSAGE,/);
  assert.match(render, /ButtonComponent\.renderButton\(\{\s*label: 'Reload',[^}]*'data-reload-changed-tag-editor-album': '1'/);
  assert.equal(render.match(/state\.tagEditor\.changedAlbum\) els\.applyButton\.disabled = true|disabled = Boolean\(state\.tagEditor\.changedAlbum\) \|\|/g)?.length, 2,
    'both places that enable Apply keep it off');
  assert.match(read('tag-editor-and-optimistic-updates.js'),
    /TAG_EDITOR_ALBUM_CHANGED_MESSAGE = 'This album changed while it was open\. Reload to see its songs\.'/);
});
