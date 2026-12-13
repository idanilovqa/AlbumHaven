const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtime = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');

function load(...filenames) {
  const context = {
    encodeURIComponent,
    escapeHtml: value => String(value ?? '').replaceAll('"', '&quot;'),
    ButtonComponent: require(path.join(runtime, '..', 'button-component.js')),
  };
  vm.createContext(context);
  for (const filename of ['player-track-source.js', ...filenames]) {
    vm.runInContext(fs.readFileSync(path.join(runtime, filename), 'utf8'), context, { filename });
  }
  return context;
}

test('a track is named by its file, its opaque reference, or its CUE segment', () => {
  const { playerTrackSource } = load();

  assert.equal(playerTrackSource({ path: 'C:/Music/One.flac' }), '/track?path=C%3A%2FMusic%2FOne.flac');
  assert.equal(playerTrackSource({ mediaRef: 'MediaRef1' }), '/track?ref=MediaRef1');
  assert.equal(playerTrackSource({ cueSegmentRef: 'cue:tone-two' }), '/track?cue=cue%3Atone-two');
  // A CUE row's path is its segment reference, with or without the reference beside it.
  assert.equal(playerTrackSource({ path: 'cue:tone-two', cueSegmentRef: 'cue:tone-two' }), '/track?cue=cue%3Atone-two');
  assert.equal(playerTrackSource({ path: 'cue:tone-two' }), '/track?cue=cue%3Atone-two');
});

test("the track table's play button carries the shared source for every kind of track", () => {
  const { buildAlbumTrackPlayButtonHtml, playerTrackSource } = load('album-track-table.js');
  for (const track of [
    { path: 'C:/Music/One.flac' },
    { path: 'cue:tone-two', cueSegmentRef: 'cue:tone-two' },
    { mediaRef: 'MediaRef1' },
  ]) {
    assert.equal(buildAlbumTrackPlayButtonHtml(track).match(/data-src="([^"]*)"/)[1], playerTrackSource(track));
  }
});
