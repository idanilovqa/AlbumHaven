const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'utility-loaders-and-cover-lookup.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
// The tag-editor list names each track through the shared problematic-album helpers.
const albumHelpersPath = path.join(path.dirname(helperPath), 'problematic-album-helpers.js');
const albumHelpersSource = fs.readFileSync(albumHelpersPath, 'utf8');

function loadHelpers() {
  const context = {
    deepCloneJson(value) {
      return JSON.parse(JSON.stringify(value));
    },
    formatAlbumDuration() {
      return '';
    },
    formatCanonicalAlbumDuration(seconds) {
      const totalSeconds = Math.max(0, Math.floor(Number(seconds) || 0));
      const totalMinutes = Math.floor(totalSeconds / 60);
      const hours = Math.floor(totalMinutes / 60);
      const minutes = totalMinutes % 60;
      if (hours) return `${hours}h ${minutes}m`;
      return `${totalMinutes}m ${String(totalSeconds % 60).padStart(2, '0')}s`;
    },
    findVisibleAlbumByTrackPaths() {
      return null;
    },
  };
  vm.createContext(context);
  vm.runInContext(albumHelpersSource, context, { filename: albumHelpersPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

function createTagEditorTrackButton(path) {
  let pendingMarker = null;
  return {
    getAttribute(name) {
      return name === 'data-tag-editor-track' ? path : '';
    },
    insertAdjacentHTML(_position, html) {
      pendingMarker = {
        html,
        remove() { pendingMarker = null; },
      };
    },
    querySelector(selector) {
      return selector === '[data-tag-editor-pending="1"]' ? pendingMarker : null;
    },
  };
}

test('non-album tag-editor collections preserve blank track-owned identity fields', () => {
  const context = loadHelpers();
  const values = context.getTrackTagInitialValues({
    artist: 'Display Artist',
    tag_artist: '',
    album_artist: '',
    album: '',
  }, {
    name: 'Non-album tracks',
    album_artist: 'Selected Artist',
    tag_editor_collection: true,
  });

  assert.equal(values.artist, '');
  assert.equal(values.album_artist, '');
  assert.equal(values.album, '');
});

test('shared tag-editor list shows a title instead of an opaque member identity', () => {
  const context = loadHelpers();

  assert.equal(typeof context.getTagEditorTrackDisplayName, 'function');
  assert.equal(context.getTagEditorTrackDisplayName({
    path: 'opaque-resume-token',
    media_ref: 'opaque-resume-token',
    title: 'Loose Song',
  }), 'Loose Song');
  // A file track's path is an opaque reference; the server names the file beside it.
  assert.equal(context.getTagEditorTrackDisplayName({
    path: 'opaque-track-ref',
    file_name: '01 Track.flac',
    title: 'Track',
  }), '01 Track.flac');
  // Owner 2026-11-17: a CUE track listed its opaque cue: key; it shows its number and title instead.
  assert.equal(context.getTagEditorTrackDisplayName({
    cue_segment_ref: 'cue:3fb2807b0d795d5b',
    track_number: 1,
    title: 'Thin Low Sine',
  }), '01. Thin Low Sine');
  assert.equal(context.getTagEditorTrackDisplayName({ cue_segment_ref: 'cue:untitled' }), 'Track');
});

test('shared tag-editor identity keeps pathless CUE tracks selectable and editable', () => {
  const context = loadHelpers();
  const cueTrack = {
    cue_segment_ref: 'cue:logical-track',
    title: 'Logical CUE track',
    album: 'CUE Album',
  };
  const album = {
    name: 'CUE Album',
    tracks: [cueTrack],
    selected_track_paths: ['cue:logical-track'],
  };

  assert.equal(context.getTagEditorTrackIdentity(cueTrack), 'cue:logical-track');
  assert.deepEqual(Array.from(context.getTagEditorTracks(album, 'selected')), [cueTrack]);
  context.state = {
    tagEditor: {
      tracks: [cueTrack],
      selectedPaths: ['cue:logical-track'],
      anchorPath: 'cue:logical-track',
    },
  };
  assert.deepEqual(Array.from(context.getSelectedTagEditorPaths([cueTrack])), ['cue:logical-track']);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.buildChangedTagEditorUpdates(album, [cueTrack], {
      'cue:logical-track': {
        ...context.getTrackTagInitialValues(cueTrack, album),
        title: 'Corrected title',
      },
    }))),
    { 'cue:logical-track': { title: 'Corrected title' } },
  );
});

test('shared tag-editor keeps the CUE format label separate from pending state', () => {
  const context = loadHelpers();

  assert.equal(context.getTagEditorTrackFormat({
    cue_segment_ref: 'cue:logical-track',
  }), 'CUE');
});

test('CUE prior-track End and next-track INDEX 01 produce one shared boundary correction', () => {
  const context = loadHelpers();
  const tracks = [
    {
      cue_segment_ref: 'cue:track-1',
      cue_structure: { base_revision_sha256: 'a'.repeat(64), start_frame: 0, end_frame: 900 },
    },
    {
      cue_segment_ref: 'cue:track-2',
      cue_structure: { base_revision_sha256: 'a'.repeat(64), start_frame: 900, end_frame: 1800 },
    },
  ];

  const fromPriorEnd = context.buildCueBoundaryCorrection(
    tracks,
    'cue:track-1',
    'end',
    '00:14:00',
  );
  const fromNextStart = context.buildCueBoundaryCorrection(
    tracks,
    'cue:track-2',
    'index_01',
    '00:14:00',
  );

  assert.deepEqual(JSON.parse(JSON.stringify(fromPriorEnd)), {
    cue_segment_ref: 'cue:track-2',
    base_revision_sha256: 'a'.repeat(64),
    start_frame: 1050,
    moves: [],
  });
  assert.deepEqual(fromPriorEnd, fromNextStart);
  assert.equal(context.formatCueTimecode(1050), '00:14:00');
  assert.throws(() => context.buildCueBoundaryCorrection(
    tracks,
    'cue:track-1',
    'end',
    '00:14:75',
  ), /frames 0-74/);
  assert.throws(() => context.buildCueBoundaryCorrection(
    [{ ...tracks[0], cue_structure: { start_frame: 0, end_frame: 900 } }, tracks[1]],
    'cue:track-1',
    'index_01',
    '00:01:00',
  ), /revision/i);
});

test('selected track mode filters the shared Edit Tags input without reordering it', () => {
  const context = loadHelpers();
  const album = {
    tracks: [{ path: 'one' }, { path: 'two' }, { path: 'three' }],
    selected_track_paths: ['three', 'one'],
  };

  assert.deepEqual(
    Array.from(context.getTagEditorTracks(album, 'selected'), track => track.path),
    ['one', 'three'],
  );
});

test('collection names roundtrip through initial values and name-only edit payloads', () => {
  const context = loadHelpers();
  const track = { path: 'C:/Music/Random/song.mp3', exception_type: 'Custom Collection', custom_collection_name: 'Old name' };
  const initial = context.getTrackTagInitialValues(track, { tag_editor_collection: true });
  assert.equal(initial.custom_collection_name, 'Old name');
  const updates = context.buildChangedTagEditorUpdates({}, [track], {
    [track.path]: { ...initial, custom_collection_name: 'Road trip' },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(updates)), {
    [track.path]: { custom_collection_name: 'Road trip' },
  });
});

test('album type roundtrips through Edit Tags and updates the optimistic release type', () => {
  const context = loadHelpers();
  const path = 'C:/Music/Artist/Single/01 Track.flac';
  const album = {
    name: 'Single',
    album_artist: 'Artist',
    release_type: 'ALBUM',
    tracks: [{ path, album: 'Single', album_artist: 'Artist', title: 'Track', album_type: 'Album' }],
  };
  const initial = context.getTrackTagInitialValues(album.tracks[0], album);
  assert.equal(initial.album_type, 'Album');

  const updates = context.buildChangedTagEditorUpdates(album, album.tracks, {
    [path]: { ...initial, album_type: 'Single' },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(updates)), {
    [path]: { album_type: 'Single' },
  });

  const [updatedAlbum] = context.buildOptimisticUpdatedAlbumsFromEdits(album, updates);
  assert.equal(updatedAlbum.release_type, 'Single');
  assert.equal(updatedAlbum.tracks[0].album_type, 'Single');
});

test('exception suggestions come from the currently loaded library scope', () => {
  const context = loadHelpers();
  context.state = {
    view: {
      non_album_tracks: [
        { exception_type: 'Archive outtake' },
        { exception_type: 'Interview' },
      ],
    },
  };
  assert.deepEqual(Array.from(context.getLibraryExceptionTypeChoices()), [
    'Interview',
    'Non-album rarity',
    'Custom Collection',
    'Archive outtake',
  ]);
  context.state.view.non_album_tracks = [{ exception_type: 'Main-library bootleg' }];
  assert.ok(!context.getLibraryExceptionTypeChoices().includes('Archive outtake'));
});

test('name-only edits immediately regroup an existing loose custom collection', () => {
  const context = loadHelpers();
  const track = { path: 'C:/Music/Random/song.mp3', album: 'Random', exception_type: 'Custom Collection', custom_collection_name: 'Old name' };
  context.state = { view: { non_album_tracks: [track] } };
  const tracks = context.applyTagEditsToNonAlbumView({ tracks: [track] }, {
    [track.path]: { custom_collection_name: 'Road trip' },
  });
  assert.equal(tracks.length, 1);
  assert.equal(tracks[0].custom_collection_name, 'Road trip');
});

test('album detail tag editor preserves an explicitly blank track Album', () => {
  const context = loadHelpers();
  const values = context.getTrackTagInitialValues({
    album: '',
    artist: 'E2E Rarity Artist',
    title: 'Rename Track 2',
  }, {
    name: 'Queued Album Rename Fixture',
    album_artist: 'E2E Rarity Artist',
  });

  assert.equal(values.album, '');
});

test('blank Album edit immediately adds the track to the Other projection', () => {
  const context = loadHelpers();
  const path = 'C:\\Music\\Artist\\Album\\02 - Track.mp3';
  context.state = { view: { non_album_tracks: [] } };

  const tracks = context.applyTagEditsToNonAlbumView({
    album_artist: 'Artist',
    tracks: [{ path, title: 'Track', artist: 'Artist', track_number: 2 }],
  }, {
    [path]: { album: '' },
  });

  assert.equal(tracks.length, 1);
  assert.equal(tracks[0].path, path);
  assert.equal(tracks[0].album, '');
  assert.equal(tracks[0].exception_type, '');
});

test('blank Album edit immediately refreshes the Non-album tracks control', () => {
  const context = loadHelpers();
  const path = 'C:\\Music\\Artist\\Album\\02 - Track.mp3';
  let controlSyncs = 0;
  context.state = { view: { non_album_tracks: [] } };
  context.updateGalleryMainControls = () => { controlSyncs += 1; };

  context.applyTagEditsToNonAlbumView({
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{ path, title: 'Track', artist: 'Artist', track_number: 2 }],
  }, {
    [path]: { album: '' },
  });

  assert.equal(controlSyncs, 1);
});

test('exception-only rarity edit immediately adds the track to the non-album projection', () => {
  const context = loadHelpers();
  const path = 'C:\\Music\\Artist\\Album\\01 - Track.mp3';
  context.state = { view: { non_album_tracks: [] } };

  const tracks = context.applyTagEditsToNonAlbumView({
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{
      path,
      title: 'Track',
      artist: 'Artist',
      album: 'Album',
      track_number: 1,
      exception_type: '',
    }],
  }, {
    [path]: { exception_type: 'Non-album rarity' },
  });

  assert.equal(tracks.length, 1);
  assert.equal(tracks[0].path, path);
  assert.equal(tracks[0].album, 'Album');
  assert.equal(tracks[0].exception_type, 'Non-album rarity');
});

test('all exposed tag fields are applied optimistically and committed values replace them authoritatively', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Artist\\Album\\01 - Track.flac';
  const album = {
    name: 'Album',
    album_artist: 'Artist',
    year: 2001,
    tracks: [{
      path: trackPath,
      artist: 'Artist',
      album_artist: 'Artist',
      album: 'Album',
      title: 'Track',
      genre: 'Rock',
      year: 2001,
      track_number: 1,
      disc_number: 1,
      disc_number_raw: '1/1',
      total_discs: 1,
      disc_subtitle: '',
      exception_type: '',
      edition: '',
      album_rating: 4,
    }],
  };
  const optimisticValues = {
    artist: 'Optimistic Artist',
    album_artist: 'Optimistic Album Artist',
    album: 'Optimistic Album',
    title: 'Optimistic Track',
    genre: 'Folk',
    year: '2002',
    track_number: '2',
    disc_number: '3',
    total_discs: '4',
    disc_subtitle: 'Act III',
    exception_type: '',
    edition: 'Optimistic Edition',
    album_rating: '8',
  };
  const committedValues = {
    ...optimisticValues,
    artist: 'Committed Artist',
    title: 'Committed Track',
    album_rating: '9',
  };
  context.state = {
    tagEditor: {
      album,
      tracks: album.tracks,
      values: { [trackPath]: { ...optimisticValues } },
    },
    view: { non_album_tracks: [] },
  };

  const optimisticAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [trackPath]: optimisticValues,
  });
  const optimisticTrack = optimisticAlbums[0].tracks[0];
  context.installCommittedTagValues(album, { [trackPath]: committedValues });

  assert.deepEqual(
    JSON.parse(JSON.stringify({
      artist: optimisticTrack.artist,
      album_artist: optimisticTrack.album_artist,
      album: optimisticTrack.album,
      title: optimisticTrack.title,
      genre: optimisticTrack.genre,
      year: optimisticTrack.year,
      track_number: optimisticTrack.track_number,
      disc_number: optimisticTrack.disc_number,
      disc_number_raw: optimisticTrack.disc_number_raw,
      total_discs: optimisticTrack.total_discs,
      disc_subtitle: optimisticTrack.disc_subtitle,
      exception_type: optimisticTrack.exception_type,
      edition: optimisticTrack.edition,
      album_rating: optimisticTrack.album_rating,
    })),
    {
      ...optimisticValues,
      year: 2002,
      track_number: 2,
      disc_number: 3,
      disc_number_raw: '3/4',
      total_discs: 4,
      disc_subtitle: 'Act III',
      // The file's rating tag stays; the typed rating is the album's app rating.
      album_rating: 4,
    },
  );
  assert.equal(optimisticAlbums[0].album_preference.rating, 8);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.tagEditor.values[trackPath])),
    committedValues,
  );
  assert.equal(context.state.tagEditor.tracks[0].artist, 'Committed Artist');
  assert.equal(context.state.tagEditor.tracks[0].title, 'Committed Track');
  assert.equal(context.state.tagEditor.tracks[0].album_rating, 9);
});

test('committed blank Album and None exception remain in the Other projection', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Artist\\Album\\02 - Track.flac';
  const album = {
    name: 'Album',
    album_artist: 'Artist',
    tracks: [{
      path: trackPath,
      artist: 'Artist',
      album: 'Album',
      title: 'Track',
      exception_type: 'Non-album rarity',
    }],
  };
  context.state = { tagEditor: {}, view: { non_album_tracks: [] } };

  context.installCommittedTagValues(album, {
    [trackPath]: { album: '', exception_type: '' },
  });

  assert.equal(context.state.view.non_album_tracks.length, 1);
  assert.equal(context.state.view.non_album_tracks[0].path, trackPath);
  assert.equal(context.state.view.non_album_tracks[0].album, '');
  assert.equal(context.state.view.non_album_tracks[0].exception_type, '');
});

test('a committed Exception asks for the artist Loose Tracks count again; a title edit does not', () => {
  const context = loadHelpers();
  const trackPath = 'C:\Music\Artist\Album\01 - Track.flac';
  const album = { name: 'Album', album_artist: 'Artist', tracks: [{ path: trackPath, album: 'Album', title: 'Track' }] };
  let asked = 0;
  context.hydrateArtistNonAlbumAvailability = () => { asked += 1; return Promise.resolve(1); };
  context.state = { tagEditor: {}, view: { non_album_tracks: [], non_album_track_count: 0, non_album_track_count_scope: 'scope' } };

  context.installCommittedTagValues(album, { [trackPath]: { title: 'Renamed' } });
  assert.equal(asked, 0);
  assert.equal(context.state.view.non_album_track_count_scope, 'scope');

  context.installCommittedTagValues(album, { [trackPath]: { exception_type: 'Non-album rarity' } });
  assert.equal(asked, 1);
  assert.equal(context.state.view.non_album_track_count_scope, undefined);
});

test('pending tag diff controls Apply eligibility and exact track-row markers', () => {
  const context = loadHelpers();
  const changedPath = 'C:\\Music\\Artist\\Album\\01 Changed.flac';
  const unchangedPath = 'C:\\Music\\Artist\\Album\\02 Unchanged.flac';
  const album = {
    name: 'Album',
    album_artist: 'Artist',
    tracks: [
      { path: changedPath, album: 'Album', album_artist: 'Artist', title: 'Original title' },
      { path: unchangedPath, album: 'Album', album_artist: 'Artist', title: 'Unchanged' },
    ],
  };
  const changedButton = createTagEditorTrackButton(changedPath);
  const unchangedButton = createTagEditorTrackButton(unchangedPath);
  const applyButton = { disabled: true };
  context.state = {
    tagEditor: {
      album,
      tracks: album.tracks,
      values: Object.fromEntries(album.tracks.map((track) => [
        track.path,
        context.getTrackTagInitialValues(track, album),
      ])),
    },
  };
  context.state.tagEditor.values[changedPath].title = 'Proposed title';
  context.getTagEditorElements = () => ({
    applyButton,
    list: {
      querySelectorAll() { return [changedButton, unchangedButton]; },
    },
  });

  const pending = context.syncTagEditorPendingChanges();

  assert.deepEqual(Object.keys(pending), [changedPath]);
  assert.equal(applyButton.disabled, false);
  assert.match(
    changedButton.querySelector('[data-tag-editor-pending="1"]').html,
    /aria-label="Pending changes"/,
  );
  assert.equal(unchangedButton.querySelector('[data-tag-editor-pending="1"]'), null);

  context.state.tagEditor.values[changedPath].title = 'Original title';
  context.syncTagEditorPendingChanges();

  assert.equal(applyButton.disabled, true);
  assert.equal(changedButton.querySelector('[data-tag-editor-pending="1"]'), null);
});

test('blank Album remains applicable without an Exception', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Artist\\Album\\01 Track.flac';
  const album = {
    name: 'Album',
    album_artist: 'Artist',
    tracks: [
      { path: trackPath, album: 'Album', album_artist: 'Artist', title: 'Track' },
    ],
  };
  const attributes = new Map();
  const albumInput = {
    setAttribute(name, value) { attributes.set(name, value); },
    removeAttribute(name) { attributes.delete(name); },
  };
  const applyButton = { disabled: true };
  context.state = {
    tagEditor: {
      album,
      tracks: album.tracks,
      values: {
        [trackPath]: {
          ...context.getTrackTagInitialValues(album.tracks[0], album),
          album: '',
        },
      },
    },
  };
  context.getTagEditorElements = () => ({
    albumInput,
    applyButton,
    list: { querySelectorAll() { return []; } },
  });

  context.syncTagEditorPendingChanges();

  assert.equal(attributes.has('aria-invalid'), false);
  assert.equal(attributes.has('aria-describedby'), false);
  assert.equal(applyButton.disabled, false);
});

test('optimistic album rename preserves album year when detail tracks omit year', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Kaipa\\2026 - Sommargryningsljus\\01 Track.flac';
  const album = {
    key: 'kaipa::sommargryningsljus::2026',
    name: 'Sommargryningsljus',
    album_artist: 'Kaipa',
    year: 2026,
    tracks: [{
      path: trackPath,
      album: 'Sommargryningsljus',
      album_artist: 'Kaipa',
      title: 'Track',
    }],
  };

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [trackPath]: { album: 'Sommargryningsljus (Renamed)' },
  });

  assert.equal(updatedAlbums.length, 1);
  assert.equal(updatedAlbums[0].year, 2026);
  assert.equal(updatedAlbums[0].tracks[0].year, 2026);
});

test('optimistic album split preserves release ordering metadata for the inserted card', () => {
  const context = loadHelpers();
  const firstPath = 'C:\\Music\\Artist\\Remixes\\01 First.flac';
  const secondPath = 'C:\\Music\\Artist\\Remixes\\02 Second.flac';
  const album = {
    key: 'artist::remixes::2026',
    name: 'Remixes',
    album_artist: 'Artist',
    year: 2026,
    release_date: '2026-07-03',
    edition: 'Fixture Edition',
    album_preference: { rating: 8 },
    tracks: [
      {
        path: firstPath,
        album: 'Remixes',
        album_artist: 'Artist',
        title: 'First',
        duration_seconds: 64,
      },
      {
        path: secondPath,
        album: 'Remixes',
        album_artist: 'Artist',
        title: 'Second',
        duration_seconds: 8,
      },
    ],
  };

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [firstPath]: { album: 'Remixes 2' },
  });
  const insertedAlbum = updatedAlbums.find((item) => item.name === 'Remixes 2');
  const sourceAlbum = updatedAlbums.find((item) => item.name === 'Remixes');

  assert.ok(insertedAlbum);
  assert.ok(sourceAlbum);
  assert.equal(insertedAlbum.total_duration_display, '1m 04s');
  assert.equal(sourceAlbum.total_duration_display, '0m 08s');
  assert.deepEqual(
    JSON.parse(JSON.stringify(insertedAlbum.album_preference)),
    album.album_preference,
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(sourceAlbum.album_preference)),
    album.album_preference,
  );
  assert.notStrictEqual(insertedAlbum.album_preference, sourceAlbum.album_preference);
  assert.equal(
    insertedAlbum.release_date,
    album.release_date,
    'the optimistic new card must sort in the same release-date position as its authoritative replacement',
  );
  assert.equal(
    insertedAlbum.edition,
    album.edition,
    'the optimistic new card must keep the canonical album edition in its identity key',
  );
  assert.equal(
    insertedAlbum.key,
    'artist::remixes 2::fixture edition',
    'ordinary optimistic album keys must match the authoritative artist/name/edition identity',
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(insertedAlbum.tracks.map((track) => track.edition))),
    [album.edition],
    'tracks without detail-level edition metadata must inherit the canonical album edition',
  );

  const separateReleaseAlbums = context.buildOptimisticUpdatedAlbumsFromEdits({
    ...album,
    key: 'artist::remixes::fixture edition::year::2026',
  }, {
    [firstPath]: { album: 'Remixes 2' },
  });
  assert.equal(
    separateReleaseAlbums.find((item) => item.name === 'Remixes 2')?.key,
    'artist::remixes 2::fixture edition',
    'a renamed destination must not inherit a separate-release rule owned by the source base key',
  );
  assert.equal(
    separateReleaseAlbums.find((item) => item.name === 'Remixes')?.key,
    'artist::remixes::fixture edition::year::2026',
    'the unchanged source base must retain its explicit separate-release year segment',
  );
});

test('optimistic source split publishes exact full membership for both resulting albums', () => {
  const context = loadHelpers();
  const sourceTracks = Array.from({ length: 15 }, (_value, index) => ({
    path: `D:\\Synthetic Music\\DDT\\Studio Records\\${String(index + 1).padStart(2, '0')}.mp3`,
    title: `Studio Track ${index + 1}`,
    album: 'Studio Records',
    album_artist: 'DDT',
    track_number: index + 1,
  }));
  const album = {
    key: 'ddt::studio-records',
    name: 'Studio Records',
    album_artist: 'DDT',
    year: 1999,
    preview_only: false,
    track_count_preview: 15,
    track_paths: sourceTracks.map((track) => track.path),
    tracks: sourceTracks,
  };

  const candidates = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [sourceTracks[0].path]: { album: 'Studio Records3' },
  });
  const source = candidates.find((candidate) => candidate.name === album.name);
  const suffix = candidates.find((candidate) => candidate.name === 'Studio Records3');

  assert.ok(source);
  assert.equal(source.preview_only, false);
  assert.equal(source.track_count_preview, 14);
  assert.deepEqual(
    Array.from(source.track_paths),
    sourceTracks.slice(1).map((track) => track.path),
  );
  assert.deepEqual(
    Array.from(source.tracks, (track) => track.path),
    sourceTracks.slice(1).map((track) => track.path),
  );
  assert.ok(suffix);
  assert.equal(suffix.preview_only, false);
  assert.equal(suffix.track_count_preview, 1);
  assert.deepEqual(Array.from(suffix.track_paths), [sourceTracks[0].path]);
  assert.deepEqual(Array.from(suffix.tracks, (track) => track.path), [sourceTracks[0].path]);
});

test('optimistic year split publishes distinct request keys for every resulting year', () => {
  const context = loadHelpers();
  const firstPath = 'D:\\Synthetic Music\\Rarity Artist\\Year Split\\01.mp3';
  const secondPath = 'D:\\Synthetic Music\\Rarity Artist\\Year Split\\02.mp3';
  const album = {
    key: 'rarity artist::year split',
    name: 'Year Split',
    album_artist: 'Rarity Artist',
    year: 2004,
    tracks: [
      {
        path: firstPath,
        album: 'Year Split',
        album_artist: 'Rarity Artist',
        year: 2004,
      },
      {
        path: secondPath,
        album: 'Year Split',
        album_artist: 'Rarity Artist',
        year: 2004,
      },
    ],
  };

  const candidates = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [firstPath]: { year: '2014' },
  });

  assert.deepEqual(
    Array.from(candidates, (candidate) => candidate.key).sort(),
    [
      'rarity artist::year split::year::2004',
      'rarity artist::year split::year::2014',
    ],
  );
});

test('album-only split preserves raw album-artist credits without an implicit artist edit', () => {
  const context = loadHelpers();
  const firstPath = 'C:\\Music\\ДДТ\\Студийные записи\\01 First.flac';
  const secondPath = 'C:\\Music\\ДДТ\\Студийные записи\\02 Second.flac';
  const album = {
    key: 'ддт::студийные записи::1988',
    name: 'Студийные записи',
    album_artist: 'Юрий Шевчук / ДДТ',
    year: 1988,
    tracks: [
      {
        path: firstPath,
        album: 'Студийные записи',
        album_artist: 'Юрий Шевчук / ДДТ',
        title: 'First',
      },
      {
        path: secondPath,
        album: 'Студийные записи',
        album_artist: 'Юрий Шевчук / ДДТ',
        title: 'Second',
      },
    ],
  };
  context.findVisibleAlbumByTrackPaths = () => ({
    album_artist: 'Юрий Шевчук / ДДТ',
    name: 'Студийные записи',
  });

  const albumOnlyCandidates = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [firstPath]: { album: 'Студийные записи2' },
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(albumOnlyCandidates.map((candidate) => ({
      albumArtist: candidate.album_artist,
      name: candidate.name,
      trackAlbumArtists: candidate.tracks.map((track) => track.album_artist),
    })).sort((left, right) => left.name.localeCompare(right.name)))),
    [
      {
        albumArtist: 'Юрий Шевчук / ДДТ',
        name: 'Студийные записи',
        trackAlbumArtists: ['Юрий Шевчук / ДДТ'],
      },
      {
        albumArtist: 'Юрий Шевчук / ДДТ',
        name: 'Студийные записи2',
        trackAlbumArtists: ['Юрий Шевчук / ДДТ'],
      },
    ],
  );

  const explicitArtistCandidates = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [firstPath]: {
      album: 'Студийные записи2',
      album_artist: 'Юрий Шевчук',
    },
  });
  const explicitlyCreditedSuffix = explicitArtistCandidates.find(
    (candidate) => candidate.name === 'Студийные записи2',
  );
  assert.equal(explicitlyCreditedSuffix?.album_artist, 'Юрий Шевчук');
  assert.equal(explicitlyCreditedSuffix?.tracks[0]?.album_artist, 'Юрий Шевчук');
});

test('album-only split preserves server-owned per-track artist rows in optimistic albums', () => {
  const context = loadHelpers();
  const ddtPath = 'C:\\Music\\DDT\\Studio Records\\04.mp3';
  const shevchukPath = 'C:\\Music\\DDT\\Studio Records\\09.mp3';
  const album = {
    key: 'ddt::studio-records',
    name: 'Студийные записи',
    album_artist: 'ДДТ / Юрий Шевчук',
    year: 1990,
    tracks: [
      {
        path: ddtPath,
        album: 'Студийные записи',
        artist: 'ДДТ',
        album_artist: 'ДДТ',
        title: 'Предчувствие гражданской войны',
      },
      {
        path: shevchukPath,
        album: 'Студийные записи',
        artist: 'Юрий Шевчук',
        album_artist: 'Юрий Шевчук',
        title: 'Ариозо Германа',
      },
    ],
    track_rows: [
      { path: ddtPath, title: 'Предчувствие гражданской войны', secondary_artist: 'ДДТ' },
      { path: shevchukPath, title: 'Ариозо Германа', secondary_artist: 'Юрий Шевчук' },
    ],
  };

  const candidates = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [ddtPath]: { album: 'Студийные записи5' },
  });
  const source = candidates.find((candidate) => candidate.name === 'Студийные записи');
  const suffix = candidates.find((candidate) => candidate.name === 'Студийные записи5');

  assert.deepEqual(
    JSON.parse(JSON.stringify(source?.track_rows || [])),
    [{ path: shevchukPath, title: 'Ариозо Германа', secondary_artist: 'Юрий Шевчук' }],
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(suffix?.track_rows || [])),
    [{ path: ddtPath, title: 'Предчувствие гражданской войны', secondary_artist: 'ДДТ' }],
  );
});

test('single-artist split from Various Artists matches the authoritative album header credit', () => {
  const context = loadHelpers();
  const soloPath = 'C:\\Music\\Various Artists\\Signals\\01 Signal.flac';
  const ensemblePaths = Array.from({ length: 4 }, (_value, index) => (
    `C:\\Music\\Various Artists\\Signals\\${index + 2} Ensemble.flac`
  ));
  const album = {
    key: 'various artists::signals',
    name: 'Signals',
    album_artist: 'Various Artists',
    tracks: [
      {
        path: soloPath,
        album: 'Signals',
        artist: 'Solo Voice',
        album_artist: 'Various Artists',
        title: 'Signal (feat. Featured Voice)',
      },
      ...ensemblePaths.map((path, index) => ({
        path,
        album: 'Signals',
        artist: `Ensemble ${index + 1}`,
        album_artist: 'Various Artists',
        title: `Ensemble Signal ${index + 1}`,
      })),
    ],
    track_rows: [
      {
        path: soloPath,
        title: 'Signal',
        secondary_artist: 'Solo Voice / feat. Featured Voice',
      },
      ...ensemblePaths.map((path, index) => ({
        path,
        title: `Ensemble Signal ${index + 1}`,
        secondary_artist: `Ensemble ${index + 1}`,
      })),
    ],
  };

  const candidates = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [soloPath]: { album: 'Signals Solo' },
  });
  const destination = candidates.find((candidate) => candidate.name === 'Signals Solo');

  assert.equal(destination?.album_artist, 'Solo Voice');
  assert.equal(destination?.key, 'solo voice::signals solo');
  assert.deepEqual(
    JSON.parse(JSON.stringify(destination?.track_rows || [])),
    [{ path: soloPath, title: 'Signal', secondary_artist: 'feat. Featured Voice' }],
  );
});

// The table draws a row's credit from its parts when it has them, so they must follow its text.
const creditRow = (path, title, parts) => ({
  path, title, secondary_credit: parts,
  secondary_artist: parts.map(({ lead = '', name, join }) => `${lead}${name}${join}`).join('') || null,
});

test('a single-artist split takes the new album artist out of the credit parts too', () => {
  const context = loadHelpers();
  const paths = [1, 2, 3].map((number) => `C:/Music/Various Artists/Signals/0${number}.flac`);
  const [guestPath, sharedPath, otherPath] = paths;
  const artists = ['Solo Voice', 'Solo Voice', 'Ensemble One'];
  const guest = { lead: 'feat. ', name: 'Featured Voice', join: '', artist: 'Featured Voice' };
  const album = {
    key: 'various artists::signals', name: 'Signals', album_artist: 'Various Artists',
    tracks: paths.map((path, index) => ({ path, album: 'Signals', artist: artists[index],
      album_artist: 'Various Artists', title: `Signal ${index + 1}`, track_number: index + 1 })),
    track_rows: [
      creditRow(guestPath, 'Signal 1', [{ name: 'Solo Voice', join: ' / ' }, guest]),
      creditRow(sharedPath, 'Signal 2', [{ name: 'Second Voice', join: ' / ' }, { name: 'Solo Voice', join: '' }]),
      creditRow(otherPath, 'Signal 3', [{ name: 'Ensemble One', join: '' }]),
    ],
  };
  const candidates = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [guestPath]: { album: 'Signals Solo' }, [sharedPath]: { album: 'Signals Solo' },
  });
  const destination = candidates.find((candidate) => candidate.name === 'Signals Solo');
  assert.equal(destination.album_artist, 'Solo Voice');
  assert.deepEqual(JSON.parse(JSON.stringify(destination.track_rows)), [
    creditRow(guestPath, 'Signal 1', [guest]),
    creditRow(sharedPath, 'Signal 2', [{ name: 'Second Voice', join: '' }]),
  ]);
});

test("an edited track artist's row drops the server's credit parts", () => {
  const context = loadHelpers();
  const path = 'C:/Music/Artist/Album/01 Signal.flac';
  const [edited] = context.buildOptimisticUpdatedAlbumsFromEdits({
    key: 'artist::album', name: 'Album', album_artist: 'Artist',
    tracks: [{ path, album: 'Album', artist: 'Old Guest', album_artist: 'Artist', title: 'Signal' }],
    track_rows: [creditRow(path, 'Signal', [{ name: 'Old Guest', join: '' }])],
  }, { [path]: { artist: 'New Guest' } });
  assert.deepEqual(JSON.parse(JSON.stringify(edited.track_rows)), [
    { path, title: 'Signal', secondary_artist: 'New Guest' },
  ]);
});

test('compilation split preserves an explicitly edited destination album artist', () => {
  const context = loadHelpers();
  const trackPath = 'C:/Music/Compilation/01 Signal.flac';
  const album = {
    key: 'various artists::signals', name: 'Signals', album_artist: 'Various Artists',
    tracks: [{ path: trackPath, album: 'Signals', artist: 'Solo Voice',
      album_artist: 'Various Artists', title: 'Signal' }],
    track_rows: [{ path: trackPath, title: 'Signal', secondary_artist: 'Solo Voice' }],
  };
  const [destination] = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [trackPath]: { album: 'Solo Collection', album_artist: 'Curated Ensemble' },
  });
  assert.equal(destination.album_artist, 'Curated Ensemble');
  assert.equal(destination.key, 'curated ensemble::solo collection');
  assert.equal(destination.tracks[0].artist, 'Solo Voice');
  assert.equal(destination.tracks[0].album_artist, 'Curated Ensemble');
  // Editing credit fields replaces the server's credit row with one built from the edited track.
  assert.deepEqual(JSON.parse(JSON.stringify(destination.track_rows)), [
    { path: trackPath, title: 'Signal', secondary_artist: 'Solo Voice' },
  ]);
});

// TRACK-ARTIST-FEATURED (owner, 11-29, Dark Moor2): a track artist edited away from the album artist shows on its
// row at Save, and one edited back to the album artist no longer does.
test('a track artist edit shows on its own row at Save', () => {
  const context = loadHelpers();
  const firstPath = 'C:/Music/Dark Moor/Shadowland/01 Shadowland.mp3';
  const secondPath = 'C:/Music/Dark Moor/Shadowland/02 Hand of Doom.mp3';
  const album = {
    key: 'dark moor::shadowland::2026', name: 'Shadowland', album_artist: 'Dark Moor', year: 2026,
    tracks: [
      { path: firstPath, album: 'Shadowland', artist: 'Dark Moor', album_artist: 'Dark Moor', title: 'Shadowland', track_number: 1 },
      { path: secondPath, album: 'Shadowland', artist: 'Guest', album_artist: 'Dark Moor', title: 'Hand of Doom', track_number: 2 },
    ],
    track_rows: [
      { path: firstPath, title: 'Shadowland', secondary_artist: null },
      { path: secondPath, title: 'Hand of Doom', secondary_artist: 'Guest' },
    ],
  };
  const [edited] = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [firstPath]: { artist: 'Dark Moor2' },
    [secondPath]: { artist: 'Dark Moor' },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(edited.track_rows)), [
    { path: firstPath, title: 'Shadowland', secondary_artist: 'Dark Moor2' },
    { path: secondPath, title: 'Hand of Doom', secondary_artist: null },
  ]);
});

test("optimistic album split never turns the files' rating tag into the app rating", () => {
  const context = loadHelpers();
  const firstPath = 'C:\\Music\\Artist\\Legacy\\01 First.flac';
  const secondPath = 'C:\\Music\\Artist\\Legacy\\02 Second.flac';
  const album = {
    key: 'artist::legacy::2026',
    name: 'Legacy',
    album_artist: 'Artist',
    year: 2026,
    album_rating: 8,
    tracks: [
      {
        path: firstPath,
        album: 'Legacy',
        album_artist: 'Artist',
        title: 'First',
        album_rating: '',
      },
      {
        path: secondPath,
        album: 'Legacy',
        album_artist: 'Artist',
        title: 'Second',
        album_rating: '',
      },
    ],
  };

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [firstPath]: { album: 'Legacy 2' },
  });
  const insertedAlbum = updatedAlbums.find((item) => item.name === 'Legacy 2');
  const sourceAlbum = updatedAlbums.find((item) => item.name === 'Legacy');

  assert.equal(insertedAlbum?.album_preference?.rating ?? null, null);
  assert.equal(sourceAlbum?.album_preference?.rating ?? null, null);
});

test('optimistic album split inherits the visible source preference when modal data omits it', () => {
  const context = loadHelpers();
  const firstPath = 'C:\\Music\\Artist\\Visible\\01 First.flac';
  const secondPath = 'C:\\Music\\Artist\\Visible\\02 Second.flac';
  const sourceTrackPaths = new Set([firstPath, secondPath]);
  context.findVisibleAlbumByTrackPaths = (trackPaths) => {
    assert.deepEqual(Array.from(trackPaths), Array.from(sourceTrackPaths));
    return {
      album_preference: { rating: 8, loved: true },
      album_rating: 8,
    };
  };
  const album = {
    key: 'artist::visible::2026',
    name: 'Visible',
    album_artist: 'Artist',
    year: 2026,
    album_rating: '',
    tracks: [
      {
        path: firstPath,
        album: 'Visible',
        album_artist: 'Artist',
        title: 'First',
        album_rating: '',
      },
      {
        path: secondPath,
        album: 'Visible',
        album_artist: 'Artist',
        title: 'Second',
        album_rating: '',
      },
    ],
  };

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [firstPath]: { album: 'Visible 2' },
  });
  const insertedAlbum = updatedAlbums.find((item) => item.name === 'Visible 2');
  const sourceAlbum = updatedAlbums.find((item) => item.name === 'Visible');

  assert.deepEqual(
    JSON.parse(JSON.stringify(insertedAlbum?.album_preference)),
    { rating: 8, loved: true },
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(sourceAlbum?.album_preference)),
    { rating: 8, loved: true },
  );
  assert.notStrictEqual(insertedAlbum.album_preference, sourceAlbum.album_preference);
});

test('one selected track album edit leaves sibling tracks in the source album', () => {
  const context = loadHelpers();
  const firstPath = 'C:\\Music\\Artist\\Remixes\\01 First.flac';
  const secondPath = 'C:\\Music\\Artist\\Remixes\\02 Second.flac';
  const album = {
    key: 'artist::remixes::2026',
    name: 'Remixes',
    album_artist: 'Artist',
    year: 2026,
    tracks: [
      { path: firstPath, album: 'Remixes', album_artist: 'Artist', title: 'First' },
      { path: secondPath, album: 'Remixes', album_artist: 'Artist', title: 'Second' },
    ],
  };
  const initialValues = Object.fromEntries(album.tracks.map((track) => [
    track.path,
    context.getTrackTagInitialValues(track, album),
  ]));
  initialValues[firstPath].album = 'Remixes 2';

  const updates = context.buildChangedTagEditorUpdates(album, album.tracks, initialValues);
  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, updates);

  assert.deepEqual(JSON.parse(JSON.stringify(updates)), {
    [firstPath]: { album: 'Remixes 2' },
  });
  assert.deepEqual(
    JSON.parse(JSON.stringify(updatedAlbums.map((item) => ({
      name: item.name,
      paths: item.tracks.map((track) => track.path),
    })))),
    [
      { name: 'Remixes 2', paths: [firstPath] },
      { name: 'Remixes', paths: [secondPath] },
    ],
  );
});

test('production optimistic builder preserves exact split and immediate re-merge membership', () => {
  const context = loadHelpers();
  const tracks = Array.from({ length: 4 }, (_value, index) => ({
    path: `C:\\Music\\DDT\\Remixes\\0${index + 1}.flac`,
    album: 'Remixes',
    album_artist: 'DDT',
    title: `Track ${index + 1}`,
    track_number: index + 1,
  }));
  const original = {
    key: 'ddt::remixes',
    name: 'Remixes',
    album_artist: 'DDT',
    preview_only: false,
    tracks,
  };

  const split = context.buildOptimisticUpdatedAlbumsFromEdits(original, {
    [tracks[0].path]: { album: 'Remixes 2' },
    [tracks[1].path]: { album: 'Remixes 2' },
  });
  const splitSource = split.find(album => album.name === 'Remixes');
  const splitDestination = split.find(album => album.name === 'Remixes 2');
  assert.deepEqual(Array.from(splitSource.tracks, track => track.path), [tracks[2].path, tracks[3].path]);
  assert.deepEqual(Array.from(splitDestination.tracks, track => track.path), [tracks[0].path, tracks[1].path]);

  context.getIndexedAlbum = key => (key === splitSource.key ? splitSource : null);
  const merged = context.buildOptimisticUpdatedAlbumsFromEdits(splitDestination, {
    [tracks[0].path]: { album: 'Remixes' },
    [tracks[1].path]: { album: 'Remixes' },
  });

  assert.equal(merged.length, 1);
  assert.equal(merged[0].name, 'Remixes');
  assert.deepEqual(
    Array.from(merged[0].tracks, track => track.path).sort(),
    tracks.map(track => track.path).sort(),
  );
});

test('optimistic re-merge joins the complete destination when the split card retained its runtime key', () => {
  const context = loadHelpers();
  const tracks = Array.from({ length: 4 }, (_value, index) => ({
    path: `C:\\Music\\DDT\\Remixes\\0${index + 1}.flac`,
    album: 'Remixes',
    album_artist: 'DDT',
    title: `Track ${index + 1}`,
    track_number: index + 1,
  }));
  const original = {
    key: 'ddt::remixes', name: 'Remixes', album_artist: 'DDT', preview_only: false, tracks,
  };
  const split = context.buildOptimisticUpdatedAlbumsFromEdits(original, {
    [tracks[0].path]: { album: 'Remixes 2' },
    [tracks[1].path]: { album: 'Remixes 2' },
  });
  const splitSource = split.find(album => album.name === 'Remixes');
  const splitDestination = {
    ...split.find(album => album.name === 'Remixes 2'),
    key: original.key,
  };
  context.getIndexedAlbum = key => (key === splitSource.key ? splitSource : null);

  const merged = context.buildOptimisticUpdatedAlbumsFromEdits(splitDestination, {
    [tracks[0].path]: { album: 'Remixes' },
    [tracks[1].path]: { album: 'Remixes' },
  });

  assert.equal(merged.length, 1);
  assert.deepEqual(
    Array.from(merged[0].tracks, track => track.path).sort(),
    tracks.map(track => track.path).sort(),
  );
});

test('blanking Album on the only track produces no optimistic gallery album', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Artist\\Only Album\\01 Only.flac';
  const album = {
    key: 'artist::only album::2009',
    name: 'Only Album',
    album_artist: 'Artist',
    year: 2009,
    tracks: [{
      path: trackPath,
      album: 'Only Album',
      album_artist: 'Artist',
      title: 'Only Track',
    }],
  };

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [trackPath]: { album: '' },
  });

  assert.deepEqual(JSON.parse(JSON.stringify(updatedAlbums)), []);
});

test('blanking Album retains a strongly inferred numbered track in its source album', () => {
  const context = loadHelpers();
  const album = {
    key: 'artist::numbered album::2009',
    name: 'Numbered Album',
    album_artist: 'Artist',
    year: 2009,
    // Opaque track references; the server names their shared album folder.
    tracks: [1, 2, 3].map((number) => ({
      path: `TrackReference0000000${number}`,
      folder_id: 'FolderReference000000001',
      album: 'Numbered Album',
      album_artist: 'Artist',
      title: `Track ${number}`,
      track_number: number,
    })),
  };

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [album.tracks[1].path]: { album: '' },
  });

  assert.equal(updatedAlbums.length, 1);
  assert.equal(updatedAlbums[0].name, 'Numbered Album');
  assert.equal(updatedAlbums[0].tracks[1].is_problematic, true);
  assert.deepEqual(
    Array.from(updatedAlbums[0].tracks, (track) => [track.title, track.album]),
    [
      ['Track 1', 'Numbered Album'],
      ['Track 2', ''],
      ['Track 3', 'Numbered Album'],
    ],
  );
});

test('blanking Album infers nothing for tracks of other or unknown album folders', () => {
  const context = loadHelpers();
  const album = {
    key: 'artist::numbered album::2009',
    name: 'Numbered Album',
    album_artist: 'Artist',
    year: 2009,
    tracks: [1, 2, 3].map((number) => ({
      path: `TrackReference0000000${number}`,
      folder_id: number === 2 ? '' : `FolderReference00000000${number}`,
      album: 'Numbered Album',
      album_artist: 'Artist',
      title: `Track ${number}`,
      track_number: number,
    })),
  };

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [album.tracks[1].path]: { album: '' },
  });

  assert.deepEqual(
    Array.from(updatedAlbums.flatMap((item) => item.tracks), (track) => [track.title, track.album]).sort(),
    [['Track 1', 'Numbered Album'], ['Track 3', 'Numbered Album']],
  );
});

test('album edit still updates every track when every track is selected', () => {
  const context = loadHelpers();
  const firstPath = 'C:\\Music\\Artist\\Remixes\\01 First.flac';
  const secondPath = 'C:\\Music\\Artist\\Remixes\\02 Second.flac';
  const album = {
    key: 'artist::remixes::2026',
    name: 'Remixes',
    album_artist: 'Artist',
    year: 2026,
    tracks: [
      { path: firstPath, album: 'Remixes', album_artist: 'Artist', title: 'First' },
      { path: secondPath, album: 'Remixes', album_artist: 'Artist', title: 'Second' },
    ],
  };
  const values = Object.fromEntries(album.tracks.map((track) => [
    track.path,
    {
      ...context.getTrackTagInitialValues(track, album),
      album: 'Remixes 2',
    },
  ]));

  assert.deepEqual(
    JSON.parse(JSON.stringify(
      context.buildChangedTagEditorUpdates(album, album.tracks, values),
    )),
    {
      [firstPath]: { album: 'Remixes 2' },
      [secondPath]: { album: 'Remixes 2' },
    },
  );
});

test('selected-track album-only rename keeps the source album year while preserving the raw track year', () => {
  const context = loadHelpers();
  const selectedPath = 'C:\\Music\\Artist\\Album\\01 Selected.flac';
  const siblingPath = 'C:\\Music\\Artist\\Album\\02 Sibling.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [
      {
        path: selectedPath,
        album: 'Album',
        album_artist: 'Artist',
        title: 'Selected',
        year: 2001,
      },
      {
        path: siblingPath,
        album: 'Album',
        album_artist: 'Artist',
        title: 'Sibling',
        year: 2000,
      },
    ],
  };
  const values = Object.fromEntries(album.tracks.map((track) => [
    track.path,
    context.getTrackTagInitialValues(track, album),
  ]));
  values[selectedPath].album = 'Album (Renamed)';

  const updates = context.buildChangedTagEditorUpdates(album, album.tracks, values);
  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, updates);

  assert.deepEqual(JSON.parse(JSON.stringify(updates)), {
    [selectedPath]: { album: 'Album (Renamed)' },
  });
  assert.deepEqual(
    JSON.parse(JSON.stringify(updatedAlbums.map((item) => ({
      name: item.name,
      year: item.year,
      tracks: item.tracks.map((track) => ({
        path: track.path,
        year: track.year,
      })),
    })))),
    [
      {
        name: 'Album (Renamed)',
        year: 2000,
        tracks: [{ path: selectedPath, year: 2001 }],
      },
      {
        name: 'Album',
        year: 2000,
        tracks: [{ path: siblingPath, year: 2000 }],
      },
    ],
  );
});

test('selected-track album split retains mounted cover authority for both cards', () => {
  const context = loadHelpers();
  const selectedPath = 'C:\\Music\\Artist\\Album\\01 Selected.flac';
  const siblingPath = 'C:\\Music\\Artist\\Album\\02 Sibling.flac';
  const coverRef = 'C:\\Music\\Artist\\Album\\cover.png';
  const coverPreviewUrl = '/cover/opaque?size=480&v=revision';
  const remoteCoverUrl = 'https://covers.example/album.jpg';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [
      { path: selectedPath, album: 'Album', album_artist: 'Artist', title: 'Selected' },
      { path: siblingPath, album: 'Album', album_artist: 'Artist', title: 'Sibling' },
    ],
  };
  context.findVisibleAlbumByTrackPaths = () => ({
    ...album,
    cover_ref: coverRef,
    cover_preview_url: coverPreviewUrl,
    remote_cover_url: remoteCoverUrl,
  });

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [selectedPath]: { album: 'Album (Renamed)' },
  });

  assert.equal(updatedAlbums.length, 2);
  for (const updatedAlbum of updatedAlbums) {
    assert.equal(updatedAlbum.cover_ref, coverRef);
    assert.equal(updatedAlbum.cover_preview_url, coverPreviewUrl);
    assert.equal(updatedAlbum.remote_cover_url, remoteCoverUrl);
  }
});

test('selected-track split uses remembered cover authority when compact state omits tracks', () => {
  const context = loadHelpers();
  const selectedPath = 'C:\\Music\\Artist\\Album\\01 Selected.flac';
  const siblingPath = 'C:\\Music\\Artist\\Album\\02 Sibling.flac';
  const coverRef = 'C:\\Music\\Artist\\Album\\cover.png';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [
      { path: selectedPath, album: 'Album', album_artist: 'Artist', title: 'Selected' },
      { path: siblingPath, album: 'Album', album_artist: 'Artist', title: 'Sibling' },
    ],
  };
  context.findRememberedRuntimeAlbumCoverAuthority = () => ({ cover_ref: coverRef });

  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, {
    [selectedPath]: { album: 'Album (Renamed)' },
  });

  assert.equal(updatedAlbums.length, 2);
  for (const updatedAlbum of updatedAlbums) {
    assert.equal(updatedAlbum.cover_ref, coverRef);
  }
});

test('title-only edit sends only title and retains one album card', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Artist\\Album\\01 Track.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [{
      path: trackPath,
      album: 'Album',
      album_artist: 'Artist',
      title: 'Old title',
      year: 2000,
      genre: 'Progressive Rock',
    }],
  };
  const values = {
    [trackPath]: {
      ...context.getTrackTagInitialValues(album.tracks[0], album),
      title: 'New title',
    },
  };

  const updates = context.buildChangedTagEditorUpdates(album, album.tracks, values);
  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, updates);

  assert.deepEqual(JSON.parse(JSON.stringify(updates)), {
    [trackPath]: { title: 'New title' },
  });
  assert.equal(updatedAlbums.length, 1);
  assert.equal(updatedAlbums[0].name, 'Album');
  assert.equal(updatedAlbums[0].year, 2000);
  assert.equal(updatedAlbums[0].tracks[0].title, 'New title');
});

test('genre-only edit sends only genre and retains one album card', () => {
  const context = loadHelpers();
  const trackPath = 'C:\\Music\\Artist\\Album\\01 Track.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [{
      path: trackPath,
      album: 'Album',
      album_artist: 'Artist',
      title: 'Track',
      year: 2000,
      genre: 'Progressive Rock',
    }],
  };
  const values = {
    [trackPath]: {
      ...context.getTrackTagInitialValues(album.tracks[0], album),
      genre: 'Art Rock',
    },
  };

  const updates = context.buildChangedTagEditorUpdates(album, album.tracks, values);
  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, updates);

  assert.deepEqual(JSON.parse(JSON.stringify(updates)), {
    [trackPath]: { genre: 'Art Rock' },
  });
  assert.equal(updatedAlbums.length, 1);
  assert.equal(updatedAlbums[0].name, 'Album');
  assert.equal(updatedAlbums[0].year, 2000);
  assert.equal(updatedAlbums[0].tracks[0].genre, 'Art Rock');
});

test('year-only edit sends only year and creates two same-name year cards', () => {
  const context = loadHelpers();
  const selectedPath = 'C:\\Music\\Artist\\Album\\01 Selected.flac';
  const siblingPath = 'C:\\Music\\Artist\\Album\\02 Sibling.flac';
  const album = {
    key: 'artist::album::2000',
    name: 'Album',
    album_artist: 'Artist',
    year: 2000,
    tracks: [
      {
        path: selectedPath,
        album: 'Album',
        album_artist: 'Artist',
        title: 'Selected',
        year: 2000,
      },
      {
        path: siblingPath,
        album: 'Album',
        album_artist: 'Artist',
        title: 'Sibling',
        year: 2000,
      },
    ],
  };
  const values = Object.fromEntries(album.tracks.map((track) => [
    track.path,
    context.getTrackTagInitialValues(track, album),
  ]));
  values[selectedPath].year = '2001';

  const updates = context.buildChangedTagEditorUpdates(album, album.tracks, values);
  const updatedAlbums = context.buildOptimisticUpdatedAlbumsFromEdits(album, updates);

  assert.deepEqual(JSON.parse(JSON.stringify(updates)), {
    [selectedPath]: { year: '2001' },
  });
  assert.deepEqual(
    JSON.parse(JSON.stringify(
      updatedAlbums.map((item) => [item.name, item.year, item.tracks.length]),
    )),
    [
      ['Album', 2001, 1],
      ['Album', 2000, 1],
    ],
  );
});

test('moving tracks to a new collection updates the library list, the open page and the tree at once', () => {
  // Owner 2026-11-18 (COLL-LIVE-01): edited tracks into "женя машина 2"; the new collection did not appear
  // in the tree and the tracks stayed in the open collection until a reload.
  const context = loadHelpers();
  const songs = ['a', 'b', 'c'].map((name) => ({
    path: `D:/Music/Женя машина/${name}.mp3`, title: name, album: '',
    exception_type: 'Custom Collection', custom_collection_name: 'Женя машина',
  }));
  const library = songs.slice();
  // A background refresh left the view with an empty copy; the owned library-wide list is the one edited.
  context.state = { view: { non_album_tracks: [], library_non_album_tracks: [] } };
  let owned = library;
  context.currentLibraryLooseTracks = () => owned;
  context.replaceCurrentLibraryLooseTracks = (tracks) => { owned = tracks; return true; };
  const calls = [];
  context.refreshOpenLooseTracksPage = () => calls.push('page');
  context.syncCustomCollectionsAfterTagEdit = () => calls.push('tree');

  context.applyTagEditsToNonAlbumView({ tracks: songs }, {
    [songs[0].path]: { custom_collection_name: 'Женя машина 2' },
    [songs[1].path]: { custom_collection_name: 'Женя машина 2' },
  });

  const names = context.state.view.library_non_album_tracks.map((track) => track.custom_collection_name);
  assert.deepEqual(JSON.parse(JSON.stringify(names)), ['Женя машина 2', 'Женя машина 2', 'Женя машина']);
  assert.equal(owned, context.state.view.library_non_album_tracks,
    'the owned list carries the edit; a re-opened page reads it, not the one from before the edit');
  assert.deepEqual(calls, ['tree', 'page']);
});

test('a Loose Tracks list known by media references keeps every track through a collection edit', () => {
  // Found while checking COLL-LIVE-01 on Sandbox1: tracks without a path were all dropped, emptying the page.
  const context = loadHelpers();
  const songs = ['m1', 'm2', 'm3'].map((ref) => ({
    media_ref: ref, title: ref, album: '', exception_type: 'Custom Collection', custom_collection_name: 'Mix',
  }));
  context.state = { view: { non_album_tracks: [], library_non_album_tracks: songs.slice() } };
  context.applyTagEditsToNonAlbumView({ tracks: [songs[0]] }, { m1: { custom_collection_name: 'Mix 2' } });
  const after = JSON.parse(JSON.stringify(context.state.view.library_non_album_tracks));
  assert.deepEqual(after.map((track) => [track.media_ref, track.custom_collection_name]), [['m1', 'Mix 2'], ['m2', 'Mix'], ['m3', 'Mix']]);
  assert.equal(after[0].path, undefined, 'a media reference is not turned into a path');
});

test('an edit that empties the open collection opens the collection its tracks went to', () => {
  // Owner 2026-11-18: "autoselect the tree to the custom collection where last portion of those tracks were just sent".
  const context = loadHelpers();
  const songs = ['a', 'b'].map((name) => ({
    path: `D:/Music/Mix/${name}.mp3`, title: name, album: '', exception_type: 'Custom Collection', custom_collection_name: 'Mix',
  }));
  let owned = songs.slice();
  context.state = { view: { non_album_tracks: [] }, ui: { nonAlbumCollectionName: 'Mix' } };
  context.currentLibraryLooseTracks = () => owned;
  context.replaceCurrentLibraryLooseTracks = (tracks) => { owned = tracks; return true; };
  context.libraryLooseTracksPageOpen = () => true;
  context.getVisibleNonAlbumTracks = ({ collectionName }) => owned.filter((track) => track.custom_collection_name === collectionName);
  const opened = [];
  let redraws = 0;
  context.openLooseTracksPage = ({ collectionName }) => opened.push(collectionName);
  context.refreshOpenLooseTracksPage = () => { redraws += 1; };

  context.applyTagEditsToNonAlbumView({ tracks: songs }, {
    [songs[0].path]: { custom_collection_name: 'Mix 2' },
    [songs[1].path]: { custom_collection_name: 'Mix 3' },
  });
  assert.deepEqual(opened, ['Mix 3']);
  assert.equal(redraws, 0);

  // An edit that leaves tracks behind keeps the page and redraws it.
  owned = songs.slice();
  context.applyTagEditsToNonAlbumView({ tracks: songs }, { [songs[0].path]: { custom_collection_name: 'Mix 2' } });
  assert.deepEqual(opened, ['Mix 3']);
  assert.equal(redraws, 1);
});

test('the Album Rating field starts from the app rating, and a typed or cleared rating shows at once', () => {
  const context = loadHelpers();
  const path = 'C:\\Music\\Artist\\Rated\\01 First.flac';
  const album = {
    key: 'artist::rated::2026',
    name: 'Rated',
    album_artist: 'Artist',
    year: 2026,
    album_rating: 6,
    album_preference: { rating: 9 },
    tracks: [{ path, album: 'Rated', album_artist: 'Artist', title: 'First', album_rating: 6 }],
  };

  assert.equal(context.getTrackTagInitialValues(album.tracks[0], album).album_rating, '9');
  assert.equal(context.getTrackTagInitialValues(album.tracks[0], { ...album, album_preference: { rating: null } })
    .album_rating, '', 'a cleared app rating started from the file rating');

  const [rated] = context.buildOptimisticUpdatedAlbumsFromEdits(album, { [path]: { album_rating: '3' } });
  assert.equal(rated.album_preference.rating, 3);
  assert.equal(rated.tracks[0].album_rating, 6, "the file's rating tag changed");
  const [cleared] = context.buildOptimisticUpdatedAlbumsFromEdits(album, { [path]: { album_rating: '' } });
  assert.equal(cleared.album_preference.rating, null);
});
