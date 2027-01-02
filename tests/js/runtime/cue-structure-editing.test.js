const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtime = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const read = name => fs.readFileSync(path.join(runtime, name), 'utf8');

function loadEditor() {
  const renders = [];
  const context = { console, state: {}, URL };
  vm.createContext(context);
  vm.runInContext(read('tag-editor-and-optimistic-updates.js'), context);
  vm.runInContext(read('utility-loaders-and-cover-lookup.js'), context);
  const tracks = [
    { cue_segment_ref: 'cue:1', cue_structure: { start_frame: 0, end_frame: 45000, base_revision_sha256: 'a'.repeat(64) } },
    { cue_segment_ref: 'cue:2', cue_structure: { start_frame: 45000, end_frame: 90000, base_revision_sha256: 'a'.repeat(64) } },
  ];
  context.state.tagEditor = { tracks, cueDraft: null, cueError: '', cueTyping: null };
  context.getTagEditorFocusedPath = () => 'cue:1';
  context.renderTagEditor = () => renders.push(context.state.tagEditor.cueTyping?.value);
  return { context, renders };
}

test('a half-typed CUE timecode stays in the field and is reported only once committed', () => {
  // Owner 2026-11-17: "Time code seems to be not editable" - every keystroke snapped the field back and
  // raised "Invalid CUE timecode." at once.
  const { context } = loadEditor();
  const editor = context.state.tagEditor;

  context.updateCueStructureDraft('index_01', '00:00:0');
  assert.equal(editor.cueDraft, null, 'nothing to apply yet');
  assert.equal(editor.cueError, '', 'no error while typing');
  assert.equal(context.getCueTypedValue({ cue_segment_ref: 'cue:1' }, 'index_01'), '00:00:0', 'the typed text stays');
  assert.equal(context.getCueTypedValue({ cue_segment_ref: 'cue:2' }, 'index_01'), null, 'another track shows its own value');

  context.updateCueStructureDraft('index_01', '00:00:0:', { commit: true });
  assert.match(editor.cueError, /^Enter the time as mm:ss or mm:ss:ff/);

  context.updateCueStructureDraft('index_01', '00:00:10');
  assert.equal(editor.cueDraft.start_frame, 10);
  assert.equal(editor.cueError, '', 'a valid value clears the error');
});

test('a typed CUE time commits to the track it was typed for after another track is selected', () => {
  // Owner 2026-11-18: an END typed for one track was committed after a click selected the last track, so it
  // failed as "CUE boundary is not editable." and the field snapped back.
  const { context } = loadEditor();
  const editor = context.state.tagEditor;
  context.updateCueStructureDraft('end', '00:12:00');
  context.getTagEditorFocusedPath = () => 'cue:2';
  context.updateCueStructureDraft('end', '00:12:00', { commit: true });
  assert.equal(editor.cueError, '');
  assert.equal(editor.cueDraft.cue_segment_ref, 'cue:2', 'END of track 1 moves the start of track 2');
  assert.equal(editor.cueDraft.start_frame, 12 * 75);
});

test('the CUE notice is a compact footer alert whose details open over the form', () => {
  // Owner 2026-11-17: "Relocate it into an expandable alert. Put it in the footer ... Don't break the page".
  const template = fs.readFileSync(path.join(runtime, '..', '..', '..', 'templates', 'partials', 'primary-modals.html'), 'utf8');
  const form = template.slice(template.indexOf('id="tag-editor-form"'), template.indexOf('id="tag-editor-footer"'));
  assert.doesNotMatch(form, /tag-editor-cue-alert/, 'no longer inside the form');
  assert.match(template, /id="tag-editor-footer">\s*<div class="tag-editor-cue-alert" id="tag-editor-cue-alert" hidden><\/div>/);
  assert.match(read('bootstrap-init.js'), /leadingElement: \[\s*document\.getElementById\('tag-editor-cue-alert'\),/);
  const loader = read('utility-loaders-and-cover-lookup.js');
  assert.match(loader, /buildSmallAlertHtml\(\{\s*severity,\s*message: state\.tagEditor\.cueError \|\| title,\s*interactive: true,/);
  assert.match(loader, /'data-toggle-tag-editor-cue-alert': '1'/);
  const css = fs.readFileSync(path.join(runtime, '..', '..', '..', 'static', 'css', 'runtime', 'utilities.css'), 'utf8');
  assert.match(css, /\.tag-editor-cue-alert__details \{\s*position: absolute;\s*bottom: calc\(100% \+ 10px\);/);
});

test('the Exception field hides on the CUE structure tab', () => {
  // Owner 2026-11-17: "Exception dropdown should not be shown - only CUE structure related edits".
  const css = fs.readFileSync(path.join(runtime, '..', '..', '..', 'static', 'css', 'runtime', 'utilities.css'), 'utf8');
  assert.match(css, /\.tag-editor-exception-field\[hidden\] \{ display: none; \}/);
});

test('a moved CUE boundary updates both track lengths in the open album at once', () => {
  // Owner 2026-11-18: "I changed the time in cue editor (first track became 5 seconds) but I don't see a change in
  // album details. it should update."
  const { context } = loadEditor();
  const cueTracks = [
    { cue_segment_ref: 'cue:1', cue_structure: { start_frame: 0, end_frame: 750 } },
    { cue_segment_ref: 'cue:2', cue_structure: { start_frame: 375, end_frame: 1500 } },
  ];
  const album = { tracks: [
    { cue_segment_ref: 'cue:1', duration_seconds: 10 },
    { cue_segment_ref: 'cue:2', duration_seconds: 10 },
  ] };
  context.state.modalReleases = [album];
  context.getCurrentTrackModalAlbum = () => album;
  context.document = { getElementById: () => ({ hidden: false }) };
  const rendered = [];
  context.renderTrackModalRelease = (value) => rendered.push(value);

  assert.equal(context.applyCueDurationsToOpenAlbums(cueTracks), true);
  assert.deepEqual(album.tracks.map((track) => track.duration_seconds), [5, 15]);
  assert.equal(rendered.length, 1, 'Album Details redraws with the new lengths');
});

test("a CUE start past the next track's corrected start moves that boundary along instead of overlapping", () => {
  // Owner 2026-12-05 (CUE-OVERLAP-01): "the border of the next cue track index should move. no overlapping."
  const { context } = loadEditor();
  const base_revision_sha256 = 'a'.repeat(64);
  const track = (ref, start_frame, end_frame) => ({ cue_segment_ref: ref, cue_structure: { start_frame, end_frame, base_revision_sha256 } });
  // Track 3 was moved from 20 s to 12 s; track 2 still carries the sheet's 20 s end.
  const tracks = [track('cue:1', 0, 750), track('cue:2', 750, 1500), { ...track('cue:3', 900, 2250), cue_boundary_corrected: true }];

  const draft = context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:15:00');
  assert.equal(draft.start_frame, 1125);
  assert.deepEqual(JSON.parse(JSON.stringify(draft.moves)), [{ cue_segment_ref: 'cue:3', start_frame: 1200 }],
    'track 3 now starts a second after track 2');
  assert.equal(context.getCueBoundaryFrames(tracks, 2, draft).index01, 1200);
  assert.equal(context.getCueBoundaryFrames(tracks, 1, draft).end, 1200);
  assert.deepEqual(JSON.parse(JSON.stringify(context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:11:00').moves)), []);
  assert.throws(
    () => context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:00:50'),
    /^Error: This time leaves no room for the other tracks\. Choose a time from 00:01:00 to 00:28:00\.$/,
  );
});

test("a moved boundary pushes earlier starts back too, and never the tracks of another image", () => {
  const { context } = loadEditor();
  const base_revision_sha256 = 'a'.repeat(64);
  const track = (ref, start_frame, end_frame, media_file_name) => ({
    cue_segment_ref: ref, cue_structure: { start_frame, end_frame, base_revision_sha256, media_file_name },
  });
  const tracks = [track('cue:1', 0, 750, 'a.wav'), track('cue:2', 750, 1500, 'a.wav'), track('cue:3', 0, 900, 'b.wav')];

  const draft = context.buildCueBoundaryCorrection(tracks, 'cue:1', 'end', '00:05');
  assert.equal(draft.cue_segment_ref, 'cue:2');
  assert.deepEqual(JSON.parse(JSON.stringify(draft.moves)), [], 'track 1 keeps its start; track 3 plays another file');
  assert.equal(context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:11:00').start_frame, 825);
  assert.throws(() => context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:19:01'), /to 00:19:00/);
  const later = [track('cue:1', 0, 750, 'a.wav'), track('cue:2', 750, 1500, 'a.wav'), track('cue:3', 1500, 2250, 'a.wav')];
  const back = context.buildCueBoundaryCorrection(later, 'cue:3', 'index_01', '00:05:00');
  assert.deepEqual(JSON.parse(JSON.stringify(back.moves)), [{ cue_segment_ref: 'cue:2', start_frame: 300 }]);
});

test('a CUE time is read leniently as mm:ss[:ff] and shown as mm:ss:ff', () => {
  // Owner 2026-12-05: "I did change the end of the track to 5s, but apply button did not become enabled" - the
  // typed "00:5:00" was refused because the seconds had one digit.
  const { context } = loadEditor();
  assert.equal(context.parseCueTimecode('00:5:00'), 5 * 75);
  assert.equal(context.parseCueTimecode('0:05:00'), 5 * 75);
  assert.equal(context.parseCueTimecode(' 00:05:7 '), (5 * 75) + 7);
  assert.equal(context.parseCueTimecode('5:00'), 5 * 60 * 75, 'two parts are minutes and seconds');
  assert.equal(context.formatCueTimecode(context.parseCueTimecode('0:5:0')), '00:05:00');
  for (const invalid of ['5', 'abc', '00:60:00', '00:05:75', '1:2:3:4', '', '-1:00']) {
    assert.throws(() => context.parseCueTimecode(invalid), /^Error: Enter the time as mm:ss or mm:ss:ff \(seconds 0-59, frames 0-74\)\.$/, invalid);
  }
});

test("typing a track's END enables Apply, moves the next track's INDEX 01 and is shown normalized", () => {
  const { context } = loadEditor();
  const editor = context.state.tagEditor;

  context.updateCueStructureDraft('end', '00:5:00');
  assert.equal(editor.cueDraft.cue_segment_ref, 'cue:2', 'Apply enables while typing');
  assert.equal(editor.cueDraft.start_frame, 5 * 75);

  context.updateCueStructureDraft('end', '00:5:00', { commit: true });
  assert.equal(editor.cueError, '');
  assert.equal(editor.cueTyping, null, 'the committed field shows the normalized time');
  const frames = index => context.getCueBoundaryFrames(editor.tracks, index, editor.cueDraft);
  assert.equal(context.formatCueTimecode(frames(0).end), '00:05:00');
  assert.equal(context.formatCueTimecode(frames(1).index01), '00:05:00', "track 2 starts where track 1 ends");
});

test('a CUE time changed back to the saved one leaves nothing to apply', () => {
  const { context } = loadEditor();
  const editor = context.state.tagEditor;
  context.updateCueStructureDraft('end', '00:05:00', { commit: true });
  assert.ok(editor.cueDraft);
  context.updateCueStructureDraft('end', '10:0:0', { commit: true });
  assert.equal(editor.cueDraft, null, 'Apply disables again');
  assert.equal(editor.cueError, '');
});

test("changing a track's INDEX 01 moves the previous track's END", () => {
  const { context } = loadEditor();
  const editor = context.state.tagEditor;
  context.getTagEditorFocusedPath = () => 'cue:2';
  context.updateCueStructureDraft('index_01', '7:30', { commit: true });
  assert.equal(editor.cueDraft.start_frame, 7 * 60 * 75 + 30 * 75);
  assert.equal(context.getCueBoundaryFrames(editor.tracks, 0, editor.cueDraft).end, editor.cueDraft.start_frame);
  assert.equal(context.getCueBoundaryFrames(editor.tracks, 1, editor.cueDraft).index01, editor.cueDraft.start_frame);
});

test("the last track's END is the image's end and a start past it is refused", () => {
  const { context } = loadEditor();
  const editor = context.state.tagEditor;
  assert.equal(context.getCueBoundaryFrames(editor.tracks, 1, null).end, 90000);
  context.getTagEditorFocusedPath = () => 'cue:2';
  context.updateCueStructureDraft('index_01', '20:00:00', { commit: true });
  assert.equal(editor.cueDraft, null);
  assert.match(editor.cueError, /Choose a time from 00:01:00 to 19:59:00\.$/);
});

test('a CUE album name edited on one track shows on the card, the tree and Album Details at once', async () => {
  // Owner, Sandbox1 2026-12-07: track 1 of "Four Tone CUE Boundary Fixture" selected, Album Name changed, Apply:
  // "Any tag change should be immediately seen in the app, regardless of the format". The album is the sheet's
  // (CUE TITLE), so every track of it takes the new name, as the server stores and publishes it.
  const { context } = loadEditor();
  const album = { name: 'Four Tone', key: 'owner::four tone', tracks: [
    { cue_segment_ref: 'cue:1', title: 'Thin Low Sine' },
    { cue_segment_ref: 'cue:2', title: 'Warm Harmonic Stack' },
  ] };
  const editor = context.state.tagEditor;
  editor.album = album;
  editor.cueBaseRevision = 'a'.repeat(64);
  editor.values = {
    'cue:1': { ...context.getTrackTagInitialValues(editor.tracks[0], album), album: 'Four Tone2' },
    'cue:2': context.getTrackTagInitialValues(editor.tracks[1], album),
  };
  const posted = [];
  context.fetch = async (url, options) => {
    if (options?.method === 'POST') posted.push(JSON.parse(options.body));
    return { ok: true, json: async () => ({ ok: true, tracks: editor.tracks }) };
  };
  const calls = [];
  context.claimTagEditViewMutation = (...args) => { calls.push(['claim', ...args]); return 'claim'; };
  context.artistTreeKeepsEditedAlbum = () => true;
  context.buildOptimisticUpdatedAlbumsFromEdits = (source, updates) => {
    calls.push(['build', source, updates]);
    return [{ ...source, name: 'Four Tone2', tracks: source.tracks.map(track => ({ ...track, album: 'Four Tone2' })) }];
  };
  context.applyTagEditToArtistTree = (...args) => calls.push(['tree', ...args]);
  context.applyUpdatedAlbumsToCurrentView = (albums, options) => { calls.push(['view', albums, options]); return albums; };
  context.updateOpenTrackModalAfterTagEdit = (...args) => calls.push(['details', ...args]);
  context.renderView = (...args) => calls.push(['render', ...args]);

  assert.equal(await context.applyCueMetadataDrafts(), true);

  assert.deepEqual(posted.map(item => [item.cue_segment_ref, item.fields]), [['cue:1', { album: 'Four Tone2' }]]);
  const [, source, updates] = calls.find(([name]) => name === 'build');
  assert.deepEqual(JSON.parse(JSON.stringify(updates)), { 'cue:1': { album: 'Four Tone2' }, 'cue:2': { album: 'Four Tone2' } });
  assert.deepEqual(source.tracks.map(track => track.path), ['cue:1', 'cue:2'], 'CUE tracks are named by their reference');
  const [, shown, options] = calls.find(([name]) => name === 'view');
  assert.equal(shown[0].name, 'Four Tone2');
  assert.deepEqual(shown[0].tracks.map(track => track.path), [undefined, undefined], 'no CUE track gets a file path');
  // Sandbox E2E, 2026-12-08: given the album with its null paths, the view kept the old card beside the new one.
  assert.deepEqual(options.originalAlbum.tracks.map(track => track.path), ['cue:1', 'cue:2'],
    'the view knows every edited track of the old album, so none of it stays behind');
  assert.equal(options.originalAlbum.key, album.key);
  assert.deepEqual(calls.find(([name]) => name === 'details')[1].tracks.map(track => track.path), ['cue:1', 'cue:2']);
  assert.deepEqual(calls.map(([name]) => name), ['claim', 'build', 'tree', 'view', 'details', 'render']);
  assert.equal(editor.album, shown[0], 'the open editor edits the renamed album from now on');
});

function rateCueAlbum({ typed, answer = () => ({ ok: true }) }) {
  const { context } = loadEditor();
  vm.runInContext(read('view-value-helpers.js'), context);
  vm.runInContext(read('utility-list-builders.js'), context);
  context.state.view = {};
  // As the album's details name each track: with its album and album artist, and no path.
  const named = { album: 'Four Tone', album_artist: 'Tone Maker' };
  const album = { name: 'Four Tone', album_artist: 'Tone Maker', key: 'tone maker::four tone', album_preference: { rating: 6 }, tracks: [
    { ...named, cue_segment_ref: 'cue:1', title: 'Thin Low Sine' },
    { ...named, cue_segment_ref: 'cue:2', title: 'Warm Harmonic Stack' },
  ] };
  const editor = context.state.tagEditor;
  editor.album = album;
  editor.cueBaseRevision = 'a'.repeat(64);
  editor.values = Object.fromEntries(editor.tracks.map((track) => {
    const reference = track.cue_segment_ref;
    return [reference, { ...context.getTrackTagInitialValues(track, album), ...typed[reference] }];
  }));
  const posted = [];
  context.fetch = async (url, options) => {
    if (options?.method !== 'POST') return { ok: true, json: async () => ({ ok: true, tracks: editor.tracks }) };
    posted.push({ url, ...JSON.parse(options.body) });
    const body = answer(posted.length);
    return { ok: body.ok, json: async () => body };
  };
  const shown = [];
  context.claimTagEditViewMutation = () => 'claim';
  context.applyTagEditToArtistTree = () => {};
  context.applyUpdatedAlbumsToCurrentView = (albums) => { shown.push(...albums); return albums; };
  context.updateOpenTrackModalAfterTagEdit = () => {};
  context.renderView = () => {};
  return { context, editor, posted, shown };
}

test("an Album Rating typed for a CUE album is saved once and shows on the card and in the editor at once", async () => {
  const { context, editor, posted, shown } = rateCueAlbum({
    typed: { 'cue:1': { album_rating: '4' }, 'cue:2': { album_rating: '4' } },
  });

  assert.equal(await context.applyCueMetadataDrafts(), true);

  assert.deepEqual(posted.map(item => [item.url, item.cue_segment_ref, item.album_rating, item.fields]),
    [['/utilities/cue-corrections', 'cue:1', '4', {}]], 'the album is rated once, and no track field is sent');
  assert.equal(shown.length, 1);
  assert.equal(shown[0].album_preference.rating, 4, 'the card and Album Details show the rating');
  assert.equal(editor.values['cue:2'].album_rating, '4', 'the open editor holds it as saved');
  assert.deepEqual(Object.keys(context.buildChangedTagEditorUpdates(editor.album, editor.tracks, editor.values)), []);
});

test('one Apply saves the titles and the rating of a CUE album, a cleared rating too', async () => {
  const { context, posted, shown } = rateCueAlbum({
    typed: { 'cue:1': { title: 'New One', album_rating: '' }, 'cue:2': { title: 'New Two', album_rating: '' } },
  });

  assert.equal(await context.applyCueMetadataDrafts(), true);

  assert.deepEqual(posted.map(item => [item.cue_segment_ref, item.fields, item.album_rating, item.write_source]), [
    ['cue:1', { title: 'New One' }, '', false],
    ['cue:2', { title: 'New Two' }, undefined, true],
  ]);
  assert.equal(shown[0].album_preference.rating, null);
});

test('a rating the server refuses is never shown as saved', async () => {
  const { context, editor, posted, shown } = rateCueAlbum({
    typed: { 'cue:1': { title: 'New One', album_rating: '11' }, 'cue:2': { title: 'New Two' } },
    answer: () => ({ ok: false, error: 'Album Rating must be a whole number from 1 to 10, or empty.' }),
  });

  await assert.rejects(context.applyCueMetadataDrafts(), /Album Rating must be a whole number/);

  assert.equal(posted.length, 1, 'nothing after the refused rating is sent');
  assert.deepEqual(shown, []);
  assert.equal(editor.album.album_preference.rating, 6);
  assert.equal(editor.values['cue:1'].album_rating, '11', 'the typed value stays in the field as unsaved');
});
