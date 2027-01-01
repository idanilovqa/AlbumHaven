// "Same as the card": the surfaces that name an album's artist follow display_artist (an applied
// MusicBrainz correction, else the name the album's release credits), and never change the tag.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtime = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');

function load(file, names, context = {}) {
  const source = fs.readFileSync(path.join(runtime, file), 'utf8').replaceAll('\r\n', '\n');
  vm.createContext(context);
  for (const name of names) {
    const start = source.indexOf(`function ${name}(`);
    assert.ok(start >= 0, name);
    vm.runInContext(source.slice(start, source.indexOf('\n}\n', start) + 3), context);
  }
  return context;
}

const credited = () => ({
  key: 'first', name: 'First Embers', year: '1999', album_artist: 'Brackenfold Choir', display_artist: 'Quillmere Duo',
});
const plain = () => ({ key: 'winter', name: 'Winter Embers', year: '2012', album_artist: 'Brackenfold Choir' });
const escapeHtml = (value) => String(value ?? '');

test('the phone page subtitle names the artist as the card does', () => {
  const context = load('mobile-navigation.js', ['mobilePageDescriptor', 'mobileHistoryAlbumKey'], {
    getAlbumRequestKey: (album) => album.key, state: { utility: {} },
  });
  for (const kind of ['album', 'cover-lookup']) {
    assert.match(context.mobilePageDescriptor(kind, credited()).subtitle, /Quillmere Duo · 1999/);
    assert.doesNotMatch(context.mobilePageDescriptor(kind, credited()).subtitle, /Brackenfold Choir/);
    assert.match(context.mobilePageDescriptor(kind, plain()).subtitle, /Brackenfold Choir · 2012/);
  }
});

test('the phone album page header carries no genre: the genres sit under the cover', () => {
  const context = load('mobile-navigation.js', ['mobilePageDescriptor', 'mobileHistoryAlbumKey'], {
    getAlbumRequestKey: (album) => album.key, state: { utility: {} },
  });
  assert.equal('genre' in context.mobilePageDescriptor('album', { ...plain(), musicbrainz_genres: ['choral'] }), false);
  const source = fs.readFileSync(path.join(runtime, 'mobile-navigation.js'), 'utf8');
  assert.doesNotMatch(source, /mobile-page-genre|musicbrainz_genre/);
});

// The split and version choosers render shared navigation-tree items: the artist is the item's subtitle.
const navigationTreeItems = () => {
  const items = [];
  return { items, window: { NavigationTree: { renderItem: (item) => { items.push(item); return ''; } } } };
};

test('the Cover Look Up subtitle and split chooser name the artist as the card does; the search keeps the tag', () => {
  const tree = navigationTreeItems();
  const context = load('cover-lookup-modal-and-drawer.js', [
    'buildCoverLookupAlbumSubtitleHtml', 'buildCoverLookupSplitReleaseItemsHtml', 'buildCoverLookupSearchQuery',
  ], { escapeHtml, window: tree.window, buildUtilityAlbumArtbox: () => '' });
  assert.match(context.buildCoverLookupAlbumSubtitleHtml(credited()), />Quillmere Duo</);
  assert.match(context.buildCoverLookupAlbumSubtitleHtml(plain()), />Brackenfold Choir</);
  context.buildCoverLookupSplitReleaseItemsHtml([credited(), { ...plain(), edition: 'Deluxe' }]);
  assert.deepEqual(tree.items.map((item) => [item.label, item.subtitle, item.year]),
    [['First Embers', 'Quillmere Duo', '1999'], ['Winter Embers', 'Brackenfold Choir · Deluxe', '2012']]);
  assert.match(context.buildCoverLookupSearchQuery(credited()), /^Brackenfold Choir /);
});

test('Cover Look Up shows and searches by the corrected title, artist and year', () => {
  const corrected = {
    ...plain(), display_title: 'Winter Embers Rekindled', display_artist: 'Brackenfold Singers', display_year: '2011', artist_corrected: true,
  };
  const tree = navigationTreeItems();
  const context = load('cover-lookup-modal-and-drawer.js', [
    'buildCoverLookupAlbumSubtitleHtml', 'buildCoverLookupSplitReleaseItemsHtml', 'buildCoverLookupSearchQuery',
  ], { escapeHtml, window: tree.window, buildUtilityAlbumArtbox: () => '' });
  assert.equal(context.buildCoverLookupSearchQuery(corrected), 'Brackenfold Singers Winter Embers Rekindled 2011 album cover');
  const heading = context.buildCoverLookupAlbumSubtitleHtml(corrected);
  for (const shown of ['>Brackenfold Singers<', '>Winter Embers Rekindled<', '>2011<']) assert.ok(heading.includes(shown), shown);
  context.buildCoverLookupSplitReleaseItemsHtml([corrected]);
  assert.deepEqual(tree.items.map((item) => [item.label, item.subtitle, item.year]), [['Winter Embers Rekindled', 'Brackenfold Singers', '2011']]);
});

test('Cover Look Up keeps corrected names through a cover save and drops an undone one when its gallery is read', () => {
  const corrected = { ...plain(), album_id: 7, display_title: 'Winter Embers Rekindled', display_artist: 'Brackenfold Singers', display_year: '2011', artist_corrected: true };
  const state = { coverLookup: { modal: { album: { ...corrected } }, tasks: [{ id: 't', album_payload: { ...corrected } }] } };
  const context = load('cover-lookup-modal-and-drawer.js', [
    'findCoverLookupAlbumReplacement', 'withShownCoverLookupNames', 'syncCoverLookupAlbumReferences', 'applyCoverLookupGalleryPayload',
  ], {
    state, buildTrackPathSignature: () => '', persistCoverLookupNotificationTasks() {}, renderCoverLookupDrawer() {},
    splitCoverLookupLocalArt: (gallery) => gallery, reconcileCoverLookupLocalInventory: (_album, gallery) => gallery,
  });
  context.syncCoverLookupAlbumReferences([{ ...plain(), album_id: 7, display_year: '2012', cover_path: 'new' }]);
  for (const album of [state.coverLookup.modal.album, state.coverLookup.tasks[0].album_payload]) {
    assert.deepEqual([album.cover_path, album.display_title, album.display_artist, album.display_year],
      ['new', 'Winter Embers Rekindled', 'Brackenfold Singers', '2011']);
  }
  try {
    context.applyCoverLookupGalleryPayload({ album: { album_id: 7, key: 'winter', display_title: null, display_year: null, artist_corrected: false } });
  } catch { /* only the album matters here */ }
  const { display_title: title, display_artist: artist } = state.coverLookup.modal.album;
  assert.deepEqual([title, artist], [null, undefined]);
});

test('the Album Details loading title names the artist as the card does', () => {
  for (const [album, title] of [[credited(), 'Quillmere Duo - First Embers - 1999'], [plain(), 'Brackenfold Choir - Winter Embers - 2012']]) {
    const els = { overlay: {}, title: {}, subtitle: {} };
    const context = load('track-modal-lightbox-helpers.js', ['renderTrackModalLoadingState'], {
      getTrackModalElements: () => els,
      buildAlbumArtboxHtml: () => { throw new Error('past the title'); },
    });
    try { context.renderTrackModalLoadingState(album); } catch { /* only the title matters here */ }
    assert.equal(els.title.textContent, title);
  }
});

test('the version chooser names each album\'s artist as the card does', () => {
  const tree = navigationTreeItems();
  const context = load('modal-and-overlay-helpers.js', ['buildVersionPickerListHtml'], {
    window: tree.window, buildUtilityAlbumArtbox: () => '',
  });
  context.buildVersionPickerListHtml([credited(), plain()]);
  assert.deepEqual(tree.items.map((item) => [item.label, item.subtitle]),
    [['First Embers', 'Quillmere Duo'], ['Winter Embers', 'Brackenfold Choir']]);
});

function playerText({ mobile, album, track }) {
  const els = { artist: { hidden: false }, title: {} };
  const context = load('player-loop-playback.js', ['albumTrackShownArtist', 'playerShownArtist', 'playerShownNames', 'renderGlobalPlayerMetadata'], {
    state: { player: { playbackQueue: album ? { albumSnapshot: album } : null } },
    usesMobilePageLayout: () => mobile,
    syncGlobalPlayerMetadataMotion: () => {},
  });
  context.renderGlobalPlayerMetadata(els, track);
  return mobile ? els.artist.textContent : els.title.textContent;
}

test('the player names the artist as the card does on phone and desktop, and keeps guests and the tag', () => {
  const album = { ...credited(), tracks: [
    { path: 'one', artist: 'Brackenfold Choir' }, { path: 'guest', artist: 'A Guest' },
    { path: 'corrected', artist: 'brackenfld', display_artist: 'Corrected Artist' },
  ] };
  const track = { path: 'one', title: 'First Embers', artist: 'Brackenfold Choir' };
  assert.equal(playerText({ mobile: true, album, track }), 'Quillmere Duo');
  assert.equal(playerText({ mobile: false, album, track }), 'Quillmere Duo - First Embers');
  assert.equal(track.artist, 'Brackenfold Choir', 'scrobbles and identities keep the tag');

  assert.equal(playerText({ mobile: true, album, track: { path: 'guest', artist: 'A Guest' } }), 'A Guest');
  assert.equal(playerText({ mobile: true, album, track: { path: 'corrected', artist: 'brackenfld' } }), 'Corrected Artist');
  // Another album's track, or no album known: the track's own artist.
  assert.equal(playerText({ mobile: true, album, track: { path: 'elsewhere', artist: 'Brackenfold Choir' } }), 'Brackenfold Choir');
  assert.equal(playerText({ mobile: true, album: null, track }), 'Brackenfold Choir');
});

test('the player names a track and its album by their corrections, as Album Details does, and keeps the tags', () => {
  const album = { ...plain(), name: 'Winter Embers (Deluxe Edition)', display_title: 'Winter Embers', tracks: [
    { path: 'corrected', title: 'Reconfort', display_title: 'Réconfort', artist: 'Brackenfold Choir' },
    { path: 'plain', title: 'First Embers', artist: 'Brackenfold Choir' },
  ] };
  const read = (track, mobile = false) => {
    const els = { artist: { hidden: false }, title: {}, albumLink: {} };
    const context = load('player-loop-playback.js', ['albumTrackShownArtist', 'playerShownArtist', 'playerShownNames', 'renderGlobalPlayerMetadata'], {
      state: { player: { playbackQueue: { albumSnapshot: album } } }, usesMobilePageLayout: () => mobile, syncGlobalPlayerMetadataMotion: () => {},
    });
    context.renderGlobalPlayerMetadata(els, track);
    return [els.title.textContent, els.albumLink.textContent];
  };
  const corrected = { path: 'corrected', title: 'Reconfort', artist: 'Brackenfold Choir', album: 'Winter Embers (Deluxe Edition)' };
  assert.deepEqual(read(corrected), ['Brackenfold Choir - Réconfort /', 'Winter Embers']);
  assert.deepEqual(read(corrected, true), ['Réconfort', 'Winter Embers']);
  assert.equal(corrected.title, 'Reconfort', 'the queued track keeps its tag');
  assert.deepEqual(read({ path: 'plain', title: 'First Embers', artist: 'Brackenfold Choir', album: 'Winter Embers (Deluxe Edition)' }),
    ['Brackenfold Choir - First Embers /', 'Winter Embers']);
  // A track of another album keeps its own names.
  assert.deepEqual(read({ path: 'elsewhere', title: 'Other', artist: 'Someone', album: 'Other Album' }), ['Someone - Other /', 'Other Album']);
});

test('the phone page header shows the corrected title with its edition beside it', () => {
  const context = load('mobile-navigation.js', ['mobilePageDescriptor', 'mobileHistoryAlbumKey'], {
    getAlbumRequestKey: (album) => album.key, state: { utility: {} }, albumTitleEdition: (album) => album.display_edition || '',
  });
  const album = { ...plain(), name: 'Winter Embers (Deluxe Edition)', display_title: 'Winter Embers', display_edition: 'Deluxe Edition' };
  const { title, titleEdition } = context.mobilePageDescriptor('album', album);
  assert.deepEqual([title, titleEdition], ['Winter Embers', 'Deluxe Edition']);
  assert.equal(context.mobilePageDescriptor('album', plain()).titleEdition, '');
  assert.equal(context.mobilePageDescriptor('cover-lookup', album).titleEdition, '');
});

test('the phone page header shows the year the card shows: the original year, else the tag year', () => {
  const context = load('mobile-navigation.js', ['mobilePageDescriptor', 'mobileHistoryAlbumKey'], {
    getAlbumRequestKey: (album) => album.key, state: { utility: {} },
  });
  const reissue = { ...plain(), album_artist: 'Brackenfold Choir', year: '2011', display_year: '1994' };
  assert.equal(context.mobilePageDescriptor('album', reissue).subtitle, 'Brackenfold Choir · 1994');
  assert.equal(context.mobilePageDescriptor('cover-lookup', reissue).subtitle.includes('1994'), true);
  assert.equal(context.mobilePageDescriptor('album', { ...reissue, display_year: '' }).subtitle, 'Brackenfold Choir · 2011');
});

const corrected = () => ({ ...credited(), name: 'frst embrs', display_title: 'First Embers' });

test('Cover Look Up names and searches a corrected album as the card does', () => {
  const tree = navigationTreeItems();
  const context = load('cover-lookup-modal-and-drawer.js', [
    'buildCoverLookupAlbumSubtitleHtml', 'buildCoverLookupSplitReleaseItemsHtml', 'buildCoverLookupSearchQuery',
  ], { escapeHtml, window: tree.window, buildUtilityAlbumArtbox: () => '', getIndexedAlbum: () => corrected() });
  const subtitle = context.buildCoverLookupAlbumSubtitleHtml(corrected());
  assert.match(subtitle, />First Embers</);
  assert.doesNotMatch(subtitle, /frst embrs/);
  context.buildCoverLookupSplitReleaseItemsHtml([{ key: 'first', name: 'frst embrs' }]);
  assert.equal(tree.items[0].label, 'First Embers');
  assert.match(context.buildCoverLookupSearchQuery(corrected()), / First Embers /);
  const phone = load('mobile-navigation.js', ['mobilePageDescriptor', 'mobileHistoryAlbumKey'], {
    getAlbumRequestKey: (album) => album.key, state: { utility: {} },
  });
  assert.match(phone.mobilePageDescriptor('cover-lookup', corrected()).subtitle, /^First Embers · /);
});

test('questions and save alerts name a corrected album as the card does', () => {
  const move = load('modal-and-overlay-helpers.js', ['buildAlbumMoveConfirmMessage']);
  const edit = load('tag-editor-and-optimistic-updates.js',
    ['buildTagEditAlertCopy', 'nameTracksInAlert', 'buildUnsavedTracksAlertMessage', 'buildMissingAlbumRemovalConfirmation'], { UNSAVED_TRACKS_NAMED: 5 });
  const texts = (album) => [
    move.buildAlbumMoveConfirmMessage(album, { targetLabel: 'Hoard' }),
    edit.buildTagEditAlertCopy(album, 2).savingMessage, edit.buildTagEditAlertCopy(album, 2).completionMessage,
    edit.buildUnsavedTracksAlertMessage(album, 2, [{ title: 'One' }]),
    edit.buildMissingAlbumRemovalConfirmation(album).message,
  ];
  for (const text of texts(corrected())) { assert.match(text, /First Embers/); assert.doesNotMatch(text, /frst embrs/); }
  for (const text of texts(plain())) assert.match(text, /Winter Embers/);
});

test('the version question, the loading title and the cover labels name a corrected album as the card does', () => {
  // Built inside long functions: each user text there reads the shown title first.
  const named = {
    'modal-and-overlay-helpers.js': ['Select the albums that are versions of', 'alt: `Album cover'],
    'track-modal-lightbox-helpers.js': ['label: `Album cover for', 'els.title.textContent = [album.display_artist'],
    'tag-editor-and-optimistic-updates.js': ['`Album cover for', 'has no cover art`', 'is unavailable`'],
    'rating-choice-dialog.js': ['`Cover of ${album.'],
  };
  for (const [file, marks] of Object.entries(named)) {
    const lines = fs.readFileSync(path.join(runtime, file), 'utf8').split(/\r?\n/);
    for (const mark of marks) {
      const found = lines.filter((line) => line.includes(mark) && /album\??\.name/.test(line));
      assert.ok(found.length, `${file}: ${mark}`);
      for (const line of found) assert.match(line, /album\??\.display_title \|\| album\??\.name/, `${file}: ${mark}`);
    }
  }
});
