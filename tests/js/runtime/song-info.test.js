const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '../../../music_app/static/js');
const RECORDING = '11111111-1111-4111-8111-111111111111';
const WORK = '22222222-2222-4222-8222-222222222222';
const OTHER = '33333333-3333-4333-8333-333333333333';

function loadContext(responses = {}) {
  const calls = [];
  const dialogs = [];
  const albums = [];
  const toasts = [];
  const context = vm.createContext({
    console, module: { exports: {} }, calls, dialogs, albums, toasts, activeAppFormDialog: null,
    escapeHtml: (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    formatTrackDuration: (seconds) => (seconds ? `${Math.floor(seconds / 60)}:${String(Math.round(seconds % 60)).padStart(2, '0')}` : ''),
    buildUtilitySectionHeading: (title) => `<h4>${title}</h4>`,
    buildUtilitySubsectionLabel: (title) => `<h5>${title}</h5>`,
    showToast: (message) => toasts.push(message),
    showAppFormDialog: (options) => { dialogs.push(options); return Promise.resolve(null); },
    openTrackModal: (album, options) => albums.push({ album, options }),
    scheduleBrowserAnimationFrame: (run) => run(),
    fetch: async (url, options = {}) => {
      const key = `${options.method || 'GET'} ${url}`;
      calls.push([key, options.body]);
      const answer = responses[key] || { status: 200, body: {} };
      return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
    },
  });
  for (const file of ['button-component.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js', 'runtime/song-info.js']) {
    vm.runInContext(fs.readFileSync(path.join(root, file), 'utf8'), context);
    if (file === 'button-component.js') context.ButtonComponent ||= context.module.exports;
  }
  return context;
}

const text = (html) => html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

function page(overrides = {}) {
  return {
    track: { track_id: 7, title: 'Harbour', artist: 'Harbourline', album_key: 'k1', album_title: 'Lights', translated_title: null },
    state: 'matched', reason: null, decision_source: 'automatic',
    recording: { mbid: RECORDING, title: 'Harbour', artist_credit: 'Harbourline', disambiguation: '', url: `https://musicbrainz.org/recording/${RECORDING}` },
    works: [{ mbid: WORK, title: 'Harbour', type: 'Song', disambiguation: '', english_title: null, attributes: [], inferred: false,
      credits: [{ role: 'composer', name: 'A. Writer' }, { role: 'lyricist', name: 'B. Poet' }], url: `https://musicbrainz.org/work/${WORK}` }],
    versions: [
      { track_id: 7, title: 'Harbour', artist: 'Harbourline', album_key: 'k1', album_title: 'Lights', duration_seconds: 185, date: '1998', this_track: true, same_recording: true, inferred: false, kind: 'studio' },
      { track_id: 9, title: 'Harbour', artist: 'Harbourline', album_key: 'k2', album_title: 'On <Stage>', duration_seconds: 200, date: '2001', this_track: false, same_recording: false, inferred: true, kind: 'live' }],
    version_count: 2, related_works: [], covers: [], cover_count: 0, releases: [], release_count: 0, recording_relations: [],
    details_pending: false, can_request: true, can_review: false, ...overrides,
  };
}

test('a song shows its credits and every local version with its kind, and names an inferred link as inferred', () => {
  const html = loadContext().buildSongInfoHtml(page());
  assert.match(text(html), /Composer A\. Writer/);
  assert.match(text(html), /Lyricist B\. Poet/);
  assert.match(text(html), /Versions in your library \(2\)/);
  assert.match(text(html), /Lights This track Harbourline Studio 1998 3:05/);
  assert.match(text(html), /Live Inferred 2001/);
  assert.match(html, /On &lt;Stage&gt;/);
  assert.match(html, new RegExp(`href="https://musicbrainz.org/work/${WORK}"`));
  assert.doesNotMatch(html, /data-song-info-save/, 'only a reviewer corrects a recording');
});

test('an English name is said to be an English name from MusicBrainz, for the track and for the song', () => {
  const named = page();
  named.track = { ...named.track, title: 'Hafen', translated_title: 'Harbour at Night' };
  named.works = [{ ...named.works[0], title: 'Hafen', english_title: 'The Harbour' }];
  const shown = text(loadContext().buildSongInfoHtml(named));
  assert.match(shown, /English name from MusicBrainz Harbour at Night/);
  assert.match(shown, /English name from MusicBrainz The Harbour/);
  assert.doesNotMatch(text(loadContext().buildSongInfoHtml(page())), /English name|Machine translation/);
  const machine = page();
  machine.track = { ...machine.track, title: 'Hafen', machine_title: 'Harbour' };
  assert.match(text(loadContext().buildSongInfoHtml(machine)), /Machine translation Harbour/);
});

test('covers, relations and other releases are listed; a cut list says how much there is', () => {
  const html = loadContext().buildSongInfoHtml(page({
    covers: [{ mbid: OTHER, title: 'Harbour', artist_credit: 'Tidemark', date: '2010', track_id: 12, url: `https://musicbrainz.org/recording/${OTHER}` }], cover_count: 40,
    related_works: [{ mbid: OTHER, title: 'Voyage Suite', relation: 'part_of', direction: 'to', track_id: null, url: `https://musicbrainz.org/work/${OTHER}` }],
    releases: [{ mbid: OTHER, title: 'Best Of', artist_credit: 'Harbourline', date: '2005', country: 'SE', type: 'Album + Compilation', local: true, url: `https://musicbrainz.org/release/${OTHER}` }], release_count: 1,
  }));
  assert.match(text(html), /Covers by other artists \(first 1 of 40\)/);
  assert.match(html, /data-open-song-info="12"/);
  assert.match(text(html), /Part of Voyage Suite/);
  assert.match(text(html), /Best Of Harbourline • 2005 • SE • Album \+ Compilation In your library/);
});

test('an unresolved track says why', () => {
  const html = loadContext().buildSongInfoHtml(page({ state: 'unresolved', reason: 'length_conflict', recording: null, works: [], versions: [] }));
  assert.match(text(html), /has another length/);
});

test('a file of several songs lists them with their starts instead of a problem, and each opens its own page', async () => {
  const songs = [{ song: 1, title: 'Harbour', start_seconds: 0, duration_seconds: 185 }, { song: 2, title: 'Low <Tide>', start_seconds: 185, duration_seconds: 200 }];
  const file = page({ state: 'unresolved', reason: 'joined_track', recording: null, works: [], versions: [], file_songs: songs, can_review: true });
  const html = loadContext().buildSongInfoHtml(file);
  assert.match(text(html), /Songs in this file \(2\)/);
  assert.match(text(html), /1 Harbour 0:00 3:05 2 Low &lt;Tide&gt; 3:05 3:20/);
  assert.doesNotMatch(text(html), /holds more than one track/);
  assert.match(html, /data-open-song-info="7" data-song-info-song="2"/);

  const second = page({ track: { ...page().track, title: 'Low Tide', song: 2, start_seconds: 185 }, file_songs: songs, can_review: true, details_pending: true,
    versions: [{ ...page().versions[0], song: 2, start_seconds: 185, title: 'Low Tide' }] });
  const context = loadContext({ 'GET /api/songs/7?song=2': { status: 200, body: second } });
  await context.openSongInfo('7', '2');
  assert.deepEqual(context.calls.map(([key]) => key), ['GET /api/songs/7?song=2', 'POST /api/songs/7/lookup?song=2']);
  assert.match(context.dialogs[0].description, /starts at 3:05 in its file/);
  const shown = context.dialogs[0].contentHtml;
  assert.match(text(shown), /Low &lt;Tide&gt; This song/);
  assert.match(text(shown), /Lights This track At 3:05/);
  assert.doesNotMatch(shown, /data-song-info-save/, 'a recording is corrected on the file, not on a song inside it');
});

test('opening a song reads it once and asks for missing details once, never polling', async () => {
  const context = loadContext({ 'GET /api/songs/7': { status: 200, body: page({ details_pending: true }) } });
  await context.openSongInfo('7');
  assert.deepEqual(context.calls.map(([key]) => key), ['GET /api/songs/7', 'POST /api/songs/7/lookup']);
  assert.equal(context.dialogs.length, 1);
  assert.equal(context.dialogs[0].expandable, true);
  const listener = loadContext({ 'GET /api/songs/7': { status: 200, body: page({ details_pending: true, can_request: false }) } });
  await listener.openSongInfo('7');
  assert.deepEqual(listener.calls.map(([key]) => key), ['GET /api/songs/7']);
});

test('a failed read says so and opens nothing', async () => {
  const context = loadContext({ 'GET /api/songs/7': { status: 503, body: {} } });
  await context.openSongInfo('7');
  assert.equal(context.dialogs.length, 0);
  assert.deepEqual([...context.toasts], ['Song info is unavailable. Try again shortly.']);
});

test('a version opens its album, and the album brings that track into view once drawn', () => {
  const context = loadContext();
  context.ALBUM_TRACK_TABLE_FOUND_FLASH_MS = 2400;
  const flashed = [];
  context.flashAlbumTrackTableFoundRow = (row) => { flashed.push(row); return true; };
  context.openSongInfoAlbum({ songInfoAlbum: 'k2', songInfoAlbumTitle: 'On Stage', songInfoTrack: '9' });
  assert.equal(context.albums[0].album.album_key, 'k2');
  // The window's own header code names the album while its details load.
  const header = fs.readFileSync(path.join(root, 'runtime/tag-editor-and-optimistic-updates.js'), 'utf8')
    .match(/function buildTrackModalHeaderHtml\([\s\S]*?\r?\n}\r?\n/)[0];
  const shown = vm.runInNewContext(`${header}; buildTrackModalHeaderHtml(album)`, {
    album: context.albums[0].album, document: {}, albumShownEdition: () => '', buildAlbumDetailsHeaderHtml: (parts) => parts.album,
    albumDisplayArtist: () => '', albumDetailsArtistCredit: () => '', albumDetailsRomanizedArtist: () => '', albumShownYear: () => '',
    albumDetailsReleaseType: () => '', buildAlbumCoverSourceMarkersHtml: () => '', buildAlbumDetailsHeaderActionsHtml: () => '',
  });
  assert.equal(shown, 'On Stage');
  const row = { id: 'row' };
  const list = { querySelector: (selector) => (selector === '[data-open-song-info="9"]' ? { closest: () => row } : null) };
  context.revealSongInfoTrack({ querySelector: () => null }, 'k2');
  context.revealSongInfoTrack(list, 'k2');
  assert.deepEqual(flashed, [row]);
  context.revealSongInfoTrack(list, 'k1');
  context.revealSongInfoTrack(list, 'k2');
  assert.equal(flashed.length, 1, 'another album ends it');
});

test('a version on the album already on screen opens nothing: its row comes into view and blinks', () => {
  const context = loadContext();
  context.ALBUM_TRACK_TABLE_FOUND_FLASH_MS = 2400;
  const flashed = [];
  context.flashAlbumTrackTableFoundRow = (row) => { flashed.push(row); return true; };
  const row = { id: 'row' };
  const list = { querySelector: (selector) => (selector === '[data-open-song-info="9"]' ? { closest: () => row } : null) };
  const modal = { overlay: { hidden: false }, list };
  context.getTrackModalElements = () => modal;
  context.openSongInfoAlbum({ songInfoAlbum: 'k2', songInfoAlbumTitle: 'On Stage', songInfoTrack: '9' });
  assert.equal(context.albums.length, 0);
  assert.deepEqual(flashed, [row]);
  // Another album's track, or Album Details closed: the album opens.
  context.openSongInfoAlbum({ songInfoAlbum: 'k3', songInfoAlbumTitle: 'Elsewhere', songInfoTrack: '11' });
  modal.overlay.hidden = true;
  context.openSongInfoAlbum({ songInfoAlbum: 'k2', songInfoAlbumTitle: 'On Stage', songInfoTrack: '9' });
  assert.deepEqual(context.albums.map(({ album }) => album.album_key), ['k3', 'k2']);
});

test('a left swipe uncovers the button of one row, a right swipe covers it; a vertical move does neither', () => {
  const context = loadContext();
  const listeners = {};
  const rows = ['a', 'b'].map(() => {
    const row = { swiped: false, querySelector: () => ({}), setAttribute() { this.swiped = true; }, removeAttribute() { this.swiped = false; } };
    row.closest = () => row;
    return row;
  });
  context.bindSongInfoSwipe({ addEventListener: (name, run) => { listeners[name] = run; }, querySelector: () => rows.find((row) => row.swiped) || null });
  const swipe = (row, dx, dy = 0) => {
    listeners.touchstart({ touches: [{ clientX: 200, clientY: 50 }], target: row });
    listeners.touchend({ touches: [], changedTouches: [{ clientX: 200 + dx, clientY: 50 + dy }], preventDefault() {} });
  };
  swipe(rows[0], -80); assert.deepEqual(rows.map((row) => row.swiped), [true, false]);
  swipe(rows[1], -80); assert.deepEqual(rows.map((row) => row.swiped), [false, true]);
  swipe(rows[0], -60, 90); assert.deepEqual(rows.map((row) => row.swiped), [false, true]);
  swipe(rows[1], 80); assert.deepEqual(rows.map((row) => row.swiped), [false, false]);
});

test('a reviewer asks for the album\'s tag proposals once per click and is told where they wait', async () => {
  const context = loadContext();
  const content = { querySelector: () => null };
  const click = { target: { closest: (selector) => (selector === '[data-song-info-propose]' ? {} : null) }, stopPropagation() {} };
  assert.match(context.buildSongInfoHtml(page({ can_review: true, tags_proposable: true })), /data-song-info-propose/);
  assert.doesNotMatch(context.buildSongInfoHtml(page({ can_review: true, tags_proposable: false })), /data-song-info-propose/);
  await context.handleSongInfoClick(click, content, page());
  assert.deepEqual(context.calls.map(([key]) => key), ['POST /api/songs/7/tag-proposals']);
  assert.match(context.toasts[0], /Edits Queue will list/);
});

test('each opened song listens on its own page, so a save never reaches a song shown before', async () => {
  const context = loadContext({ 'GET /api/songs/7': { status: 200, body: page() }, 'GET /api/songs/8': { status: 200, body: page() } });
  // The dialog's content element stays for every dialog; what is drawn into it is new each time.
  const shared = { listeners: 0, addEventListener() { this.listeners += 1; } };
  const drawn = [];
  for (const id of [7, 8]) {
    await context.openSongInfo(id);
    const own = { listeners: 0, addEventListener() { this.listeners += 1; } };
    drawn.push(own);
    context.dialogs.at(-1).onMount({ ...shared, firstElementChild: own, addEventListener: () => { shared.listeners += 1; } });
  }
  assert.equal(shared.listeners, 0);
  assert.deepEqual(drawn.map((own) => own.listeners), [1, 1]);
});

test('an answer that arrives after its dialog was closed, or while another dialog is open, opens nothing', async () => {
  const context = loadContext({ 'GET /api/songs/7': { status: 200, body: page() } });
  await context.openSongInfo(7);
  const first = context.dialogs.length;
  const pending = context.openSongInfo(7);
  context.dialogs.at(-1).onClose();
  await pending;
  assert.equal(context.dialogs.length, first, 'closed by hand meanwhile');
  vm.runInContext('activeAppFormDialog = { close() { throw new Error("another dialog was closed"); } }', context);
  await context.openSongInfo(7);
  assert.equal(context.dialogs.length, first, 'another dialog is open');
});

test('someone who may not ask MusicBrainz is told who can, and offered no Refresh that cannot help', () => {
  const context = loadContext();
  const asking = context.buildSongInfoHtml(page({ details_pending: true, can_request: true }));
  const reading = context.buildSongInfoHtml(page({ details_pending: true, can_request: false }));
  assert.match(asking, /data-song-info-refresh/);
  assert.doesNotMatch(reading, /data-song-info-refresh/);
  assert.match(reading, /It is asked when someone who may request lookups opens this song/);
});

test('a reviewer picks one of the recordings the release has for an unresolved track; a reader is only told why', async () => {
  const candidates = [{ mbid: OTHER, title: 'Harbour <live>', artist_credit: 'Harbourline', disc: 1, position: 3, duration_seconds: 201, url: `https://musicbrainz.org/recording/${OTHER}` }];
  const unresolved = page({ state: 'unresolved', reason: 'length_conflict', recording: null, works: [], versions: [], candidates });
  const context = loadContext({ 'PUT /api/songs/7/recording': { status: 200, body: { status: 'saved' } }, 'GET /api/songs/7': { status: 200, body: page() } });
  const html = context.buildSongInfoHtml({ ...unresolved, can_review: true });
  assert.match(text(html), /Recordings on the album’s MusicBrainz release.*Harbour &lt;live&gt;.*Harbourline • 1\.3 • 3:21.*Use this recording/);
  assert.match(html, new RegExp(`data-song-info-candidate="${OTHER}"`));
  assert.doesNotMatch(context.buildSongInfoHtml(unresolved), /Use this recording/);

  const helper = { textContent: '' };
  const button = { isConnected: false, dataset: { songInfoCandidate: OTHER }, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, querySelector: () => null };
  const content = { querySelector: () => helper };
  const click = { target: { closest: (selector) => (selector === '[data-song-info-candidate]' ? button : null) }, stopPropagation() {} };
  await context.handleSongInfoClick(click, content, { ...unresolved, can_review: true });
  assert.deepEqual(context.calls.find(([key]) => key.startsWith('PUT')), ['PUT /api/songs/7/recording', JSON.stringify({ recording: OTHER })]);
});

test('a save whose page cannot be read again says it was saved and frees its button', async () => {
  const context = loadContext({ 'PUT /api/songs/7/recording': { status: 200, body: { status: 'saved' } }, 'GET /api/songs/7': { status: 503, body: { detail: 'Song info is unavailable.' } } });
  const helper = { textContent: '' };
  const button = { isConnected: true, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, dataset: {}, querySelector: () => null };
  const content = { querySelector: (selector) => (selector === '[data-song-info-helper]' ? helper : { value: RECORDING }) };
  const click = { target: { closest: (selector) => (selector === '[data-song-info-save]' ? button : null) }, stopPropagation() {} };
  await context.handleSongInfoClick(click, content, page());
  assert.match(helper.textContent, /^Saved\./);
  assert.notEqual(button.disabled, true);
});

function saveClick(context, overrides = {}) {
  const helper = { textContent: '' };
  const button = { isConnected: true, dataset: {}, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, querySelector: () => null, ...overrides };
  const content = { querySelector: (selector) => (selector === '[data-song-info-helper]' ? helper : { value: RECORDING }) };
  const click = { target: { closest: (selector) => (selector === '[data-song-info-save]' ? button : null) }, stopPropagation() {} };
  return { helper, button, run: () => context.handleSongInfoClick(click, content, page()) };
}

test('a dialog closed while its save is on its way stays closed', async () => {
  const context = loadContext({ 'PUT /api/songs/7/recording': { status: 200, body: { status: 'saved' } }, 'GET /api/songs/7': { status: 200, body: page() } });
  // Closing the dialog takes its content, and the button with it, off the page.
  await saveClick(context, { isConnected: false }).run();
  assert.deepEqual(context.calls.map(([key]) => key), ['PUT /api/songs/7/recording']);
  assert.equal(context.dialogs.length, 0);
});

test('a second click while a save is on its way saves nothing more', async () => {
  const context = loadContext({ 'PUT /api/songs/7/recording': { status: 200, body: { status: 'saved' } }, 'GET /api/songs/7': { status: 200, body: page() } });
  const first = saveClick(context);
  const second = saveClick(context);
  await Promise.all([first.run(), second.run()]);
  assert.equal(context.calls.filter(([key]) => key.startsWith('PUT')).length, 1);
  // The next click after it is a save again.
  await saveClick(context).run();
  assert.equal(context.calls.filter(([key]) => key.startsWith('PUT')).length, 2);
});

test('a server with song pages turned off says so instead of asking to try again', async () => {
  const context = loadContext({ 'GET /api/songs/7': { status: 404, body: { detail: 'Song info is turned off on this server.' } } });
  await context.openSongInfo(7);
  assert.deepEqual(context.toasts, ['Song info is turned off on this server.']);
});

test('links inside Song info are buttons of the shared component and never empty', () => {
  const context = loadContext();
  const html = context.buildSongInfoHtml(page({ covers: [{ mbid: OTHER, title: '', artist_credit: 'Other Band', date: '2003', track_id: 12, url: 'u' }], cover_count: 1,
    versions: [{ ...page().versions[0], album_title: '' }] }));
  assert.match(html, /class="[^"]*ui-button[^"]*ui-text-link[^"]*"[^>]*data-open-song-info="12"|data-open-song-info="12"[^>]*class="[^"]*ui-button[^"]*ui-text-link/);
  assert.doesNotMatch(html.replace(/<svg[\s\S]*?<\/svg>/g, ''), /<button[^>]*>\s*(<span[^>]*>\s*<\/span>\s*)*<\/button>/);
});
