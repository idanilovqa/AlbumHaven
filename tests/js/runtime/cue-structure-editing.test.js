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

test("a CUE start is checked against the next track's corrected start, and says the allowed range", () => {
  const { context } = loadEditor();
  const base_revision_sha256 = 'a'.repeat(64);
  const track = (ref, start_frame, end_frame) => ({ cue_segment_ref: ref, cue_structure: { start_frame, end_frame, base_revision_sha256 } });
  // Track 3 was moved from 20 s to 12 s; track 2 still carries the sheet's 20 s end.
  const tracks = [track('cue:1', 0, 750), track('cue:2', 750, 1500), { ...track('cue:3', 900, 2250), cue_boundary_corrected: true }];

  assert.throws(
    () => context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:15:00'),
    /after 00:00:00 and before 00:12:00/,
  );
  assert.equal(context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:11:00').start_frame, 825);
});

test("the last track of a file keeps the sheet's end when the next track starts another file", () => {
  const { context } = loadEditor();
  const base_revision_sha256 = 'a'.repeat(64);
  const track = (ref, start_frame, end_frame) => ({ cue_segment_ref: ref, cue_structure: { start_frame, end_frame, base_revision_sha256 } });
  const tracks = [track('cue:1', 0, 750), track('cue:2', 750, 1500), track('cue:3', 0, 900)];

  assert.equal(context.buildCueBoundaryCorrection(tracks, 'cue:2', 'index_01', '00:11:00').start_frame, 825);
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
  assert.match(editor.cueError, /before 20:00:00/);
});
