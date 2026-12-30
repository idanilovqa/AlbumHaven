const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');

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
    played: [], state: { player: { playbackQueue: 'an album' } },
    playerTrackSource: ({ path }) => `/track?path=${path}`,
    playTrackFromPayload: (track, options) => { context.played.push({ track, options }); return Promise.resolve(true); },
    scheduleBrowserAnimationFrame: (run) => run(),
    // The album art of a version: the shared artbox, named here by what it was asked to show.
    buildUtilityAlbumArtbox: (album, { label }) => `<img data-art-key="${album.key}" data-art-ref="${album.cover_ref || ''}" alt="${label}">`,
    document: { getElementById: (id) => (id === 'navigation-tree-item-template'
      ? { textContent: fs.readFileSync(path.join(root, '../../templates/components/navigation-tree-item.html'), 'utf8') } : null) },
    fetch: async (url, options = {}) => {
      const key = `${options.method || 'GET'} ${url}`;
      calls.push([key, options.body]);
      const answer = responses[key] || { status: 200, body: {} };
      return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
    },
  });
  context.window = context;
  for (const file of ['button-component.js', 'navigation-tree.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js', 'runtime/problematic-detail-builders.js', 'runtime/song-info.js']) {
    vm.runInContext(fs.readFileSync(path.join(root, file), 'utf8'), context);
    if (file === 'button-component.js') context.ButtonComponent ||= context.module.exports;
  }
  return context;
}

const text = (html) => html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/&#10003;/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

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
  assert.match(text(html), /In your library \(2\)/);
  // A version is the shared wide tree item: album, then artist, a fat dot and the year; its marks and length follow.
  assert.match(text(html), /Lights Harbourline \u2022 1998 This track Studio 3:05/);
  assert.match(text(html), /Harbourline \u2022 2001 Live Inferred 3:20/);
  assert.match(html, /On &lt;Stage&gt;/);
  assert.equal((html.match(/data-navigation-tree-item="wide"/g) || []).length, 2);
  assert.match(html, /<button[^>]*aria-current="true"[^>]*data-song-info-album="k1"|<button[^>]*data-song-info-album="k1"[^>]*aria-current="true"/, 'this track is the selected row');
  assert.match(html, /data-art-key="k2"/, 'each version shows its album\'s art');
  assert.doesNotMatch(html, /song-info-versions/, 'no table of versions is left');
  assert.match(html, new RegExp(`href="https://musicbrainz.org/work/${WORK}"`));
  assert.doesNotMatch(html, /data-song-info-save/, 'only a reviewer corrects a recording');
});

// Contribute is offered in Problematic Files only.
test('Song info offers no way into Contribute, for a matched track or an unresolved one', () => {
  const context = loadContext();
  context.window.AlbumHavenCapabilities = { allows: () => true };
  context.buildContributionButtonHtml = (by, value) => `<button data-contribute="${by}" data-contribute-value="${value}">Add to or fix in MusicBrainz</button>`;
  for (const shown of [page(), page({ can_review: true }), page({ state: 'unresolved', reason: 'length_conflict', recording: null, works: [], versions: [] })]) {
    const html = context.buildSongInfoHtml(shown);
    assert.doesNotMatch(html, /data-contribute|Add to or fix in MusicBrainz|Add to MusicBrainz|Fix in MusicBrainz/);
  }
});

test('an English name is said to be an English name from MusicBrainz, for the track and for the song', () => {
  const named = page();
  named.track = { ...named.track, title: 'Hafen', translated_title: 'Harbour at Night' };
  named.works = [{ ...named.works[0], title: 'Hafen', english_title: 'The Harbour' }];
  const shown = text(loadContext().buildSongInfoHtml(named));
  assert.match(shown, /English name from MusicBrainz Harbour at Night/);
  assert.match(shown, /English name from MusicBrainz The Harbour/);
  assert.doesNotMatch(text(loadContext().buildSongInfoHtml(page())), /English name|Machine translation/);
  // The song's row says it: the same name is not said twice.
  const once = page();
  once.track = { ...once.track, translated_title: 'The Harbour' };
  once.works = [{ ...once.works[0], english_title: 'The Harbour' }];
  assert.equal(text(loadContext().buildSongInfoHtml(once)).match(/English name from MusicBrainz/g).length, 1);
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
  assert.match(text(shown), /Lights Harbourline \u2022 1998 This track At 3:05/);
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

test('a version opens its album', () => {
  const context = loadContext();
  context.openSongInfoAlbum({ songInfoAlbum: 'k2', songInfoAlbumTitle: 'On Stage' });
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
});

test('an album track list has no Song info column, button or swipe', () => {
  const context = loadContext();
  for (const name of ['SONG_INFO_COLUMN', 'bindSongInfoSwipe', 'revealSongInfoTrack']) assert.equal(vm.runInContext(`typeof ${name}`, context), 'undefined', name);
  const list = fs.readFileSync(path.join(root, 'runtime/tag-editor-and-optimistic-updates.js'), 'utf8');
  assert.doesNotMatch(list, /optionalColumns|song-info|SONG_INFO/i);
  assert.doesNotMatch(fs.readFileSync(path.join(root, '../css/runtime/album-track-table.css'), 'utf8'), /song-info/);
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
  // One for clicks, one for what is typed into the link field.
  assert.deepEqual(drawn.map((own) => own.listeners), [2, 2]);
});

// A song page names at most 100 versions. A keystroke that names a recording draws its badge, one that names none
// clears it, and one in another field does nothing.
test('bounded interaction: typing in the link field redraws only its own badge, however many versions the song shows', async () => {
  await measureScalePair({ id: 'js:runtime/song-info.js#openSongInfo', small: 1, large: 100,
    budgets: { requests: 0, domQueries: 7, domMutations: 2, nodesCreated: 1 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
    run: async (versions) => {
      const [version] = page().versions;
      const shown = page({ can_review: true, version_count: versions,
        versions: Array.from({ length: versions }, (_item, index) => ({ ...version, track_id: 100 + index, album_key: `k${index}` })) });
      const context = loadContext({ 'GET /api/songs/7': { status: 200, body: shown } });
      const counter = createInteractionCounter();
      await context.openSongInfo('7');
      const listeners = {};
      context.dialogs[0].onMount({ firstElementChild: { addEventListener: (name, run) => { listeners[name] = run; } } });

      let badge = '';
      const open = { get innerHTML() { return badge; }, set innerHTML(html) {
        badge = html; counter.count('domMutations'); counter.count('nodesCreated', (html.match(/<a /g) || []).length); } };
      const field = { getAttribute: () => 'musicbrainz-recording', querySelector: () => { counter.count('domQueries'); return open; } };
      const input = (own, value) => ({ value, matches: () => { counter.count('domQueries'); return own; },
        closest: () => { counter.count('domQueries'); return field; } });
      const calls = context.calls.length;
      return counter.measure(() => {
        listeners.input({ target: input(true, RECORDING) });
        assert.match(badge, new RegExp(`href="https://musicbrainz.org/recording/${RECORDING}"`));
        listeners.input({ target: input(true, 'harbour') });
        assert.equal(badge, '');
        listeners.input({ target: input(false, RECORDING) });
        assert.equal(badge, '', 'another field draws nothing here');
        counter.count('requests', context.calls.length - calls);
      });
    } });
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

test('a reviewer picks one of the recordings the release has, or pastes one, and saves; a reader is only told why', async () => {
  const candidates = [{ mbid: OTHER, title: 'Harbour <live>', artist_credit: 'Harbourline', disc: 1, position: 3, duration_seconds: 201, url: `https://musicbrainz.org/recording/${OTHER}` }];
  const unresolved = page({ state: 'unresolved', reason: 'length_conflict', recording: null, works: [], versions: [], candidates });
  const context = loadContext({ 'PUT /api/songs/7/recording': { status: 200, body: { status: 'saved' } }, 'GET /api/songs/7': { status: 200, body: page() } });
  const html = context.buildSongInfoHtml({ ...unresolved, can_review: true });
  // The shared list of suggested links: a row to pick, its evidence under the label, the service's badge to its page.
  assert.match(text(html), /Recordings on the album’s MusicBrainz release.*Harbour &lt;live&gt; Harbourline Evidence Place 1\.3 3:21/);
  assert.match(html, new RegExp(`<input class="compact-data-table-choice__input" type="radio" name="song-info-candidate" value="${OTHER}" data-detail-suggestion="${OTHER}">`));
  assert.match(html, new RegExp(`class="ui-external-link ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz.org/recording/${OTHER}"`));
  assert.doesNotMatch(html, /Use this/);
  // The shared link field, with nothing to open until a recording is pasted, and the shared searches.
  assert.match(html, /data-detail-link-field="musicbrainz-recording"[\s\S]*id="song-info-recording"[\s\S]*data-song-info-recording="1"[\s\S]*<span class="search-field-action" data-detail-link-open><\/span>/);
  assert.match(text(html), /Search for it: MusicBrainz Discogs Google Yandex/);
  assert.match(html, /href="https:\/\/musicbrainz\.org\/search\?query=Harbourline%20Harbour&amp;type=recording&amp;method=indexed"/);
  assert.doesNotMatch(context.buildSongInfoHtml(unresolved), /Save recording|data-detail-suggestion|Search for it/);

  const press = async (pasted, picked) => {
    const helper = { textContent: '' };
    const button = { isConnected: false, dataset: {}, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, querySelector: () => null };
    const content = { querySelector: (selector) => (selector === '[data-detail-link-helper]' ? helper
      : selector === '[data-song-info-recording]' ? { value: pasted } : picked ? { value: picked } : null) };
    const click = { target: { closest: (selector) => (selector === '[data-song-info-save]' ? button : null) }, stopPropagation() {} };
    await context.handleSongInfoClick(click, content, { ...unresolved, can_review: true });
    return helper.textContent;
  };
  // Nothing named: nothing is sent, and the field says what to do.
  assert.equal(await press('  ', ''), 'Pick a recording above or paste one.');
  assert.equal(context.calls.filter(([key]) => key.startsWith('PUT')).length, 0);
  await press('', OTHER);
  // A pasted recording wins over a picked one.
  await press(` ${RECORDING} `, OTHER);
  assert.deepEqual(context.calls.filter(([key]) => key.startsWith('PUT')), [
    ['PUT /api/songs/7/recording', JSON.stringify({ recording: OTHER })], ['PUT /api/songs/7/recording', JSON.stringify({ recording: RECORDING })]]);
});

test('a save whose page cannot be read again says it was saved and frees its button', async () => {
  const context = loadContext({ 'PUT /api/songs/7/recording': { status: 200, body: { status: 'saved' } }, 'GET /api/songs/7': { status: 503, body: { detail: 'Song info is unavailable.' } } });
  const helper = { textContent: '' };
  const button = { isConnected: true, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, dataset: {}, querySelector: () => null };
  const content = { querySelector: (selector) => (selector === '[data-detail-link-helper]' ? helper : { value: RECORDING }) };
  const click = { target: { closest: (selector) => (selector === '[data-song-info-save]' ? button : null) }, stopPropagation() {} };
  await context.handleSongInfoClick(click, content, page());
  assert.match(helper.textContent, /^Saved\./);
  assert.notEqual(button.disabled, true);
});

function saveClick(context, overrides = {}) {
  const helper = { textContent: '' };
  const button = { isConnected: true, dataset: {}, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, querySelector: () => null, ...overrides };
  const content = { querySelector: (selector) => (selector === '[data-detail-link-helper]' ? helper : { value: RECORDING }) };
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

test('every row of the covers list has one shape, whether the cover is in the library, on MusicBrainz, or neither', () => {
  const url = `https://musicbrainz.org/recording/${OTHER}`;
  const html = loadContext().buildSongInfoHtml(page({ cover_count: 3, covers: [
    { mbid: OTHER, title: 'Harbour', artist_credit: 'Tidemark', date: '2010', track_id: null, url },
    { mbid: OTHER, title: 'Harbour (Live)', artist_credit: 'North and Vale', date: '2012', track_id: 12, url },
    { mbid: null, title: 'Harbour Song', artist_credit: 'Copper Lane', date: '', track_id: null, url: '' }] }));
  const rows = html.slice(html.indexOf('Covers by other artists')).match(/<p class="song-info__line">[\s\S]*?<\/p>/g).slice(0, 3);
  const by = '<span class="song-info__label">by</span>';
  const icon = '<a class="ui-external-link ui-external-link--musicbrainz ui-external-link--icon-only"[^>]*>(?:(?!</a>).)*</a>';
  assert.match(rows[0], new RegExp(`^<p class="song-info__line">${icon}<span>Harbour</span>${by}<span>Tidemark • 2010</span></p>$`));
  assert.match(rows[1], new RegExp(`^<p class="song-info__line">${icon}<button[^>]*data-open-song-info="12"[^>]*>.*Harbour \\(Live\\).*</button>${by}<span>North and Vale • 2012</span></p>$`));
  assert.equal(rows[2], `<p class="song-info__line"><span>Harbour Song</span>${by}<span>Copper Lane</span></p>`);
  // The Recording line joins title and artist the same way; nothing but "by" is muted there.
  assert.match(html, new RegExp(`<a [^>]*musicbrainz.org/recording/${RECORDING}[^>]*>(?:(?!</a>).)*</a>${by}<span>[^<]+</span>`));
  for (const row of rows) assert.doesNotMatch(row.replace(/aria-label="[^"]*"|title="[^"]*"/g, ''), /MusicBrainz/);
});

test('the sub-line under the song names artist, album and track number', async () => {
  const context = loadContext({ 'GET /api/songs/7': { status: 200, body: page({ track: { ...page().track, track_number: 3 } }) } });
  await context.openSongInfo(7);
  assert.equal(context.dialogs[0].title, 'Harbour');
  assert.equal(context.dialogs[0].description, 'Harbourline \u00b7 Lights \u00b7 track 3');
});

test('the top block is one table: recording and song link to MusicBrainz by name and by the badge at the right, each credit on its own row', () => {
  const html = loadContext().buildSongInfoHtml(page({ recording: { ...page().recording, length_ms: 185000 },
    works: [{ ...page().works[0], credits: [{ role: 'composer', name: 'A. Writer' }, { role: 'lyricist', name: 'B. Poet' }, { role: 'arranger', name: 'C. Hand' }] }] }));
  const facts = html.slice(html.indexOf('id="song-info-facts"'), html.indexOf('In your library'));
  const rows = facts.match(/<div role="row"[\s\S]*?(?=<div role="row"|$)/g);
  assert.deepEqual(rows.map((row) => text(row).split(' ')[0]), ['Recording', 'Song', 'Composer', 'Lyricist', 'Arranger']);
  for (const [row, kind, id] of [[rows[0], 'recording', RECORDING], [rows[1], 'work', WORK]]) {
    assert.equal((row.match(new RegExp(`href="https://musicbrainz.org/${kind}/${id}"`, 'g')) || []).length, 2, `${kind}: its name and its badge`);
    assert.match(row, /ui-external-link--icon-only/);
  }
  assert.match(text(rows[0]), /Harbour by Harbourline \u2022 3:05/);
  assert.doesNotMatch(rows[2] + rows[3] + rows[4], /href=/, 'a credit links nowhere');
});

test('a related recording names its release and year, and is never marked with a bare "Edit"', () => {
  const url = `https://musicbrainz.org/recording/${OTHER}`;
  const html = loadContext().buildSongInfoHtml(page({ recording_relations: [
    { mbid: OTHER, title: 'Harbour (radio edit)', artist_credit: 'Harbourline', relation: 'edit', direction: 'backward', year: '1999', release_title: 'Harbour Single', url },
    { mbid: OTHER, title: 'Harbour (video)', artist_credit: 'Harbourline', relation: 'music video', direction: 'backward', year: '1998', release_title: null, url },
    { mbid: OTHER, title: 'Harbour', artist_credit: 'Harbourline', relation: 'edit', direction: 'forward', year: null, release_title: null, url },
    { mbid: OTHER, title: 'Harbour Medley', artist_credit: 'Harbourline', relation: 'medley', direction: 'forward', year: null, release_title: null, url }] }));
  const table = html.slice(html.indexOf('id="song-info-related-recordings"'));
  const rows = table.match(/<div role="row"[\s\S]*?(?=<div role="row"|$)/g).slice(0, 4).map(text);
  assert.match(rows[0], /Harbour \(radio edit\) Harbourline \u2022 Harbour Single \u2022 1999 Shortened version$/);
  assert.match(rows[1], /Harbour \(video\) Harbourline \u2022 1998 Music video/);
  assert.match(rows[2], /Harbour Harbourline Full version/);
  assert.match(rows[3], /Harbour Medley Harbourline Medley/);
  assert.match(text(html), /Related recordings \(4\)/);
  assert.doesNotMatch(table.replace(/<svg[\s\S]*?<\/svg>/g, ''), />\s*Edit\s*</i);
  assert.doesNotMatch(html, /Recording: /, 'related recordings are no longer lines under Relationships');
});

test('a press on a version plays it from its start; its album name, or a row that cannot play, opens the album', async () => {
  const versions = [
    { ...page().versions[0], play: { path: 'TrackReference7', track_id: 'TrackReference7', file_format: 'flac' }, cover_ref: 'CoverReference1' },
    { ...page().versions[1], play: { path: 'TrackReference9', track_id: 'TrackReference9', file_format: 'mp3' }, song: 2, start_seconds: 99 },
    { ...page().versions[1], track_id: 11, album_key: 'k3', album_title: 'Sheet', play: null }];
  const context = loadContext({ 'GET /api/songs/7': { status: 200, body: page({ versions, version_count: 3 }) } });
  await context.openSongInfo(7);
  const html = context.dialogs[0].contentHtml;
  const rows = html.match(/<button[^>]*data-navigation-tree-item="wide"[^>]*>/g);
  assert.match(rows[0], /data-song-info-play="TrackReference7"/);
  assert.doesNotMatch(rows[2], /data-song-info-play/);
  const data = (row) => Object.fromEntries([...row.matchAll(/data-song-info-([a-z-]+)="([^"]*)"/g)]
    .map(([, name, value]) => [`songInfo${name.replace(/(^|-)([a-z])/g, (_all, _dash, letter) => letter.toUpperCase())}`, value]));
  const press = (row, onTitle) => {
    const target = { closest: (selector) => (selector === '[data-song-info-album]' ? { dataset: data(row) }
      : selector === '.utility-list-item-title' && onTitle ? {} : null) };
    return context.handleSongInfoClick({ target, stopPropagation() {} }, null, page());
  };
  await press(rows[0], false);
  await press(rows[1], false);
  assert.deepEqual(JSON.parse(JSON.stringify(context.played)), [
    { track: { src: '/track?path=TrackReference7', path: 'TrackReference7', trackId: 'TrackReference7', fileFormat: 'flac', title: 'Harbour', artist: 'Harbourline', album: 'Lights', coverRef: 'CoverReference1', durationSeconds: 185 }, options: {} },
    { track: { src: '/track?path=TrackReference9', path: 'TrackReference9', trackId: 'TrackReference9', fileFormat: 'mp3', title: 'Harbour', artist: 'Harbourline', album: 'On &lt;Stage&gt;', coverRef: '', durationSeconds: 200 }, options: { startSeconds: 99 } }]);
  assert.equal(context.state.player.playbackQueue, null, 'the song plays alone');
  assert.equal(context.albums.length, 0);
  await press(rows[0], true);
  await press(rows[2], false);
  assert.deepEqual(context.albums.map((opened) => opened.album.album_key), ['k1', 'k3']);
  assert.equal(context.played.length, 2);
});

test('a related recording that is a video is marked as one', () => {
  const html = loadContext().buildSongInfoHtml(page({ recording_relations: [
    { mbid: OTHER, title: 'Harbour (live film)', artist_credit: 'Harbourline', relation: 'remaster', direction: 'backward', year: '2004', release_title: null, video: true, url: 'u' }] }));
  assert.match(text(html.slice(html.indexOf('id="song-info-related-recordings"'))), /Harbourline \u2022 2004 Remaster Video/);
});
