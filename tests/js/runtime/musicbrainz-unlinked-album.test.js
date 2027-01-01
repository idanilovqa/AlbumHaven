// An album unlinked from MusicBrainz in Problematic Files (row 8): "Data Correction Needed", its suggested
// releases, and the pick of one of them saved as MusicBrainz Info saves it.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

const GROUP = '00000000-0000-4000-8000-000000000431';

function unlinkedItem(suggestions = [{ release_group_mbid: GROUP, title: 'Lanterns Over Water', year: 2004,
  title_agrees: false, tracks_agree: 7, track_count: 9, musicbrainz_url: `https://musicbrainz.org/release-group/${GROUP}` }]) {
  return {
    key: 'musicbrainz-album:lanterns', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'lanterns',
    name: 'Lanterns', album_artist: 'Harbor Field', year: 2004, detail_loaded: false,
    problem_reasons: ['Data Correction Needed'],
    musicbrainz_unlinked: { album_key: 'lanterns', suggestions },
  };
}

function loadContext(item, { allowed = true } = {}) {
  const events = [];
  const context = {
    console,
    ButtonComponent,
    state: { utility: { problematicFiles: [item], selectedProblematicKey: item.key } },
    document: { querySelector: () => null },
    window: { open: () => {}, AlbumHavenCapabilities: { allows: () => allowed } },
    setTimeout: (callback) => { callback(); return 1; },
    clearTimeout: () => {},
    buildUtilityAlbumArtbox: (_album, { label }) => `<span class="album-artbox" aria-label="${label}"></span>`,
    // The list's refresh draws the opened album while it waits, as the page does, and then holds what ``listed`` says.
    loadProblematicFiles: async () => {
      events.push('reload');
      const shown = context.state.utility.problematicFiles[0];
      if (shown?.musicbrainz_release_candidates) void context.loadMusicBrainzReleaseCandidates(shown.musicbrainz_release_candidates);
      if (context.listedAfterReload) context.state.utility.problematicFiles = context.listedAfterReload;
    },
    showToast: (message) => events.push(message),
    fetch: async () => { throw new Error('no request expected'); },
  };
  vm.createContext(context);
  for (const name of ['markup-format-helpers', 'alert-components', 'compact-data-table', 'utility-list-builders', 'musicbrainz-corrections',
    'musicbrainz-album-info']) {
    vm.runInContext(read(`music_app/static/js/runtime/${name}.js`), context);
  }
  context.buildMusicBrainzLookupButtonHtml = () => '<button type="button">Look up</button>';
  // The loaded modules declare these; the fakes stay the ones under test.
  context.renderProblematicFiles = () => events.push('render');
  return { context, events };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
const BAND = '00000000-0000-4000-8000-000000000433';
const OTHER = '00000000-0000-4000-8000-000000000432';
const READ = 'GET /api/musicbrainz/albums/identity?album_key=lanterns';
const VERIFY = 'POST /api/musicbrainz/albums/identity/verify';
const SAVE = 'PUT /api/musicbrainz/albums/identity';
const CHANGED = 'This album changed, so nothing was saved. Open MusicBrainz Info again.';
const verifiedAnswer = (extra = {}) => ({ status: 'ok', entity: 'release_group', release_group_mbid: GROUP,
  title: 'Lanterns Over Water', year: 2004,
  credits: [{ name: 'Harbor Field', artist_mbid: BAND, artist_name: 'Harbor Field', join_phrase: '' }],
  tracklist: { local_count: 9, remote_count: 9, agrees: true }, artist_line: { case: 'will_belong', previous: null }, ...extra });

// The app's answers by "METHOD url"; every request is kept, and one without an answer fails as a dead network does.
function answering(context, answers) {
  const requests = [];
  context.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    requests.push([method, url, options.body ? JSON.parse(options.body) : undefined]);
    const answer = answers[`${method} ${url}`];
    if (!answer) throw new Error(`no answer for ${method} ${url}`);
    return { ok: (answer.status || 200) < 400, status: answer.status || 200, json: async () => answer.body };
  };
  return requests;
}
const choose = (context, mbid = GROUP) => context.handleMusicBrainzArtistProblemEvent({
  type: 'change',
  target: { value: mbid, matches: (selector) => selector === '[data-musicbrainz-select-identity]',
    closest: (selector) => (selector === '[data-musicbrainz-release-pick]' ? { dataset: { musicbrainzReleasePick: 'lanterns' } } : null) },
});
const save = (context) => context.handleMusicBrainzArtistProblemEvent({
  type: 'click', preventDefault() {},
  target: { matches: () => false, closest: (selector) => (selector === '[data-musicbrainz-save-release]' ? { dataset: { musicbrainzSaveRelease: 'lanterns' } } : null) },
});
const saveButton = (html) => (html.match(/<button[^>]*data-musicbrainz-save-release="lanterns"[^>]*>/) || [''])[0];
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

test('an unlinked album shows Data Correction Needed and its suggested releases to pick from, with Save off', () => {
  const item = unlinkedItem();
  const html = loadContext(item).context.buildMusicBrainzAlbumProblemDetail(item);

  assert.equal(html.match(/Data Correction Needed/g).length, 1, 'one label, in the label row');
  assert.match(html, /You unlinked this album from MusicBrainz, so no match is picked for it automatically\./);
  assert.match(html, /<strong>Suggested: Lanterns Over Water<\/strong><small>2004<\/small>/);
  assert.match(html, new RegExp(`https://musicbrainz\\.org/release-group/${GROUP}`));
  assert.match(html, /musicbrainz-identity-evidence">7 of 9 tracks agree</);
  assert.match(html, new RegExp(`<input class="musicbrainz-identity-radio" type="radio" name="problematic-musicbrainz-unlinked-suggestions-pick" value="${GROUP}"`));
  assert.doesNotMatch(html, / checked/, 'nothing is picked for him');
  assert.match(html, /<button[^>]*data-musicbrainz-save-release="lanterns"[^>]*>[\s\S]*?Save/);
  assert.match(saveButton(html), /disabled/);
  assert.doesNotMatch(html, /Pick a match in MusicBrainz Info|data-musicbrainz-info-album/, 'one place for the pick');
});

test('a suggested release links to MusicBrainz and, when known, to Discogs with the shared service badges', () => {
  const discogs = 'https://www.discogs.com/release/4310431';
  const item = unlinkedItem([
    { ...unlinkedItem().musicbrainz_unlinked.suggestions[0], discogs_url: discogs },
    { release_group_mbid: '00000000-0000-4000-8000-000000000432', title: 'Lanterns Live', year: 2006,
      musicbrainz_url: 'https://musicbrainz.org/release-group/00000000-0000-4000-8000-000000000432' },
  ]);
  const html = loadContext(item).context.buildMusicBrainzAlbumProblemDetail(item);
  const rows = html.split('class="musicbrainz-identity-line"').slice(1);

  assert.equal(rows.length, 2);
  assert.match(rows[0], new RegExp(`<span class="ui-external-link-list"><a class="ui-external-link ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz\\.org/release-group/${GROUP}"[^>]*aria-label="Open Lanterns Over Water on MusicBrainz"[^>]*>[\\s\\S]*?</a><a class="ui-external-link ui-external-link--discogs ui-external-link--icon-only" href="https://www\\.discogs\\.com/release/4310431"[^>]*aria-label="Open Lanterns Over Water on Discogs"`));
  assert.match(rows[1], /ui-external-link--musicbrainz/);
  assert.doesNotMatch(rows[1], /ui-external-link--discogs/);
});

test('evidence for one track is singular', () => {
  const { context } = loadContext(unlinkedItem());
  assert.equal(context.musicBrainzSuggestionEvidence({ tracks_agree: 1, track_count: 1 }), '1 of 1 track agrees');
  assert.equal(context.musicBrainzSuggestionEvidence({ title_agrees: true, tracks_agree: 1, track_count: 1 }), 'Title and 1 track agree');
  assert.equal(context.musicBrainzSuggestionEvidence({ tracks_agree: 1, track_count: 3 }), '1 of 3 tracks agree');
  assert.equal(context.musicBrainzSuggestionEvidence({ title_agrees: true, tracks_agree: 3, track_count: 3 }), 'Title and 3 tracks agree');
});

test('a release list can drop the "Suggested:" prefix and keep name and year on one line', () => {
  const { context } = loadContext(unlinkedItem());
  const html = context.buildMusicBrainzSuggestedReleasesHtml([{ title: 'Harbor Nights', year: 1985, tracks_agree: 6, track_count: 10 }],
    { id: 'releases', ariaLabel: 'Releases', heading: 'Release', prefix: '', oneLine: true });

  assert.doesNotMatch(html, /Suggested: /);
  assert.match(html, /<span class="musicbrainz-identity-line musicbrainz-identity-line--one-line"><strong>Harbor Nights<\/strong><small>1985<\/small><\/span>/);
});

test('with no suggestion yet there is nothing to pick: no empty table and no Save', () => {
  const item = unlinkedItem([]);
  const html = loadContext(item).context.buildMusicBrainzAlbumProblemDetail(item);

  assert.match(html, /No match is suggested yet\./);
  assert.doesNotMatch(html, /Suggested: /);
  assert.doesNotMatch(html, /musicbrainz-identity-radio|data-musicbrainz-save-release/);
});

test('a picked release is verified as MusicBrainz Info verifies a pasted ID, and the entry says what saving would do', async () => {
  const item = unlinkedItem([...unlinkedItem().musicbrainz_unlinked.suggestions,
    { release_group_mbid: OTHER, title: 'Lanterns Live', year: 2006, musicbrainz_url: `https://musicbrainz.org/release-group/${OTHER}` }]);
  const { context, events } = loadContext(item);
  const requests = answering(context, {
    [VERIFY]: { body: verifiedAnswer({ tracklist: { local_count: 9, remote_count: 10, agrees: false } }) },
    [READ]: { body: { revision: 'r1', suggestions: [] } } });

  assert.equal(choose(context), true);
  const waiting = context.buildMusicBrainzAlbumProblemDetail(item);
  assert.match(waiting, new RegExp(`value="${GROUP}" data-musicbrainz-select-identity="${GROUP}" checked`));
  assert.match(waiting, /Verifying with MusicBrainz…/);
  assert.match(saveButton(waiting), /disabled/);
  await settle();

  const html = context.buildMusicBrainzAlbumProblemDetail(item);
  assert.match(text(html), /Release: Lanterns Over Water \(2004\) This album will now belong to Harbor Field/);
  assert.match(text(html), /This album has 9 tracks; the release lists 10\. Saving still links it\./);
  assert.doesNotMatch(html, /Verifying with MusicBrainz/);
  assert.doesNotMatch(saveButton(html), /disabled/);
  assert.deepEqual(requests, [
    ['POST', '/api/musicbrainz/albums/identity/verify', { album_key: 'lanterns', reference: GROUP }],
    ['GET', '/api/musicbrainz/albums/identity?album_key=lanterns', undefined],
  ]);
  assert.deepEqual(events, ['render', 'render']);

  choose(context, OTHER);
  await settle();
  assert.deepEqual(requests.slice(2), [['POST', '/api/musicbrainz/albums/identity/verify', { album_key: 'lanterns', reference: OTHER }]],
    'what the save compares with is read once an album');
});

test('a release MusicBrainz refuses, or one that credits no artist, is never saved', async () => {
  for (const [answer, says] of [
    [{ status: 'not_found' }, /MusicBrainz action failed[\s\S]*MusicBrainz has no release group or release with that ID\./],
    [verifiedAnswer({ credits: [], artist_line: { case: 'no_artist', previous: null } }), /No MusicBrainz artist match was found/],
  ]) {
    const item = unlinkedItem();
    const { context } = loadContext(item);
    const requests = answering(context, { [VERIFY]: { body: answer }, [READ]: { body: { revision: 'r1', suggestions: [] } } });
    choose(context);
    await settle();

    const html = context.buildMusicBrainzAlbumProblemDetail(item);
    assert.match(text(html), says);
    assert.match(saveButton(html), /disabled/);
    save(context);
    await settle();
    assert.deepEqual(requests.map(([method]) => method), ['POST', 'GET'], 'nothing is sent by Save');
  }
});

test('a reviewer without the permission reads the suggested releases and gets neither a pick nor Save', () => {
  const item = unlinkedItem();
  const html = loadContext(item, { allowed: false }).context.buildMusicBrainzAlbumProblemDetail(item);
  assert.match(html, /Suggested: <\/span><strong>Lanterns Over Water<\/strong><small>2004<\/small>/);
  assert.doesNotMatch(html, /musicbrainz-identity-radio|data-musicbrainz-save-release/);
});

test('an album row keeps its MusicBrainz labels when its problem detail arrives, so its filter still lists it', () => {
  const row = { ...unlinkedItem(), key: 'album-7', entity_kind: undefined, problem_reasons: ['Missing year', 'Data Correction Needed'] };
  const { context } = loadContext(row);

  const merged = context.withRowMusicBrainzLabels(row, { key: 'album-7', problem_reasons: ['Missing year', 'Missing cover'] });

  assert.deepEqual([...merged.problem_reasons], ['Missing year', 'Missing cover', 'Data Correction Needed']);
  assert.equal(merged.musicbrainz_unlinked.album_key, 'lanterns');
  const fixed = context.withRowMusicBrainzLabels({ problem_reasons: ['Missing year'] }, { problem_reasons: [] });
  assert.deepEqual([...fixed.problem_reasons], [], 'a problem the detail no longer has goes');
});

const CANDIDATES = [
  { release_group_mbid: GROUP, title: 'Lanterns Over Water', artist_name: 'Harbor Field', year: 2004, release_track_count: 10,
    title_agrees: true, tracks_agree: 7, track_count: 9, musicbrainz_url: `https://musicbrainz.org/release-group/${GROUP}`,
    discogs_url: 'https://www.discogs.com/release/4310431' },
  { release_group_mbid: '00000000-0000-4000-8000-000000000432', title: 'Lanterns', artist_name: null, year: null,
    release_track_count: null, title_agrees: false, tracks_agree: null, track_count: 9,
    musicbrainz_url: 'https://musicbrainz.org/release-group/00000000-0000-4000-8000-000000000432', discogs_url: null },
];

function undecidedItem(reasons = ['MBID: Album not found']) {
  const { musicbrainz_unlinked: _none, ...item } = unlinkedItem();
  return { ...item, problem_reasons: reasons, musicbrainz_release_candidates: { album_key: 'lanterns', count: 2 } };
}

test('an undecided album reads its suggested releases once when it opens and lists each with both pages', async () => {
  const item = undecidedItem();
  const { context, events } = loadContext(item);
  const asked = [];
  context.fetch = async (url) => { asked.push(url); return { ok: true, json: async () => ({ suggestions: CANDIDATES }) }; };
  assert.match(context.buildMusicBrainzAlbumProblemDetail(item), /Loading suggested releases\.\.\./);

  await context.loadMusicBrainzReleaseCandidates(item.musicbrainz_release_candidates);
  await context.loadMusicBrainzReleaseCandidates(item.musicbrainz_release_candidates);

  assert.deepEqual(asked, ['/api/musicbrainz/albums/identity?album_key=lanterns']);
  assert.deepEqual(events, ['render']);
  const html = context.buildMusicBrainzAlbumProblemDetail(item);
  assert.match(html, /MusicBrainz suggests the matches below\./);
  assert.doesNotMatch(html, /Not on MusicBrainz/, 'a release that may be this album was found');
  assert.match(html, /<strong>Lanterns Over Water<\/strong><small>Harbor Field · 2004 · 10 tracks<\/small>/);
  assert.match(html, />7 of 9 tracks agree</);
  assert.match(html, /<strong>Lanterns<\/strong><\/span>/, 'what is not known is left out');
  assert.match(html, />Similar title</);
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/4310431"/);
  assert.equal(html.match(/href="https:\/\/musicbrainz\.org\/release-group\//g).length, 2);
  assert.match(saveButton(html), /disabled/);
  assert.doesNotMatch(html, /data-musicbrainz-info-album/);
});

test('Save sends the save of MusicBrainz Info with what the opened album read, says so, and the list is read anew', async () => {
  const item = undecidedItem();
  const { context, events } = loadContext(item);
  const requests = answering(context, { [READ]: { body: { revision: 'r7', suggestions: CANDIDATES } },
    [VERIFY]: { body: verifiedAnswer() }, [SAVE]: { body: { status: 'saved' } } });
  await context.loadMusicBrainzReleaseCandidates(item.musicbrainz_release_candidates);
  choose(context);
  await settle();
  context.listedAfterReload = [];

  assert.equal(save(context), true);
  save(context);
  await settle();

  assert.deepEqual(requests, [
    ['GET', '/api/musicbrainz/albums/identity?album_key=lanterns', undefined],
    ['POST', '/api/musicbrainz/albums/identity/verify', { album_key: 'lanterns', reference: GROUP }],
    ['PUT', '/api/musicbrainz/albums/identity', { album_key: 'lanterns', revision: 'r7', reference: GROUP }],
  ], 'an album that leaves the list is not read again');
  assert.deepEqual(events.slice(-2), ['MusicBrainz Info saved.', 'reload']);
  assert.equal(context.state.utility.musicBrainzReleasePick, null);
  assert.equal(context.state.utility.musicBrainzReleaseCandidates, null, 'the album reads its releases anew if it is still listed');
});

test('a refused save says why in the entry without pointing to the window, and the list and the releases are read anew', async () => {
  const item = undecidedItem();
  const { context, events } = loadContext(item);
  const requests = answering(context, { [READ]: { body: { revision: 'r7', suggestions: CANDIDATES } },
    [VERIFY]: { body: verifiedAnswer() }, [SAVE]: { status: 409, body: { detail: CHANGED } } });
  await context.loadMusicBrainzReleaseCandidates(item.musicbrainz_release_candidates);
  choose(context);
  await settle();
  save(context);
  await settle();

  assert.equal(context.state.utility.musicBrainzReleaseCandidates, null);
  assert.deepEqual(events.slice(-2), ['reload', 'render'], 'the list says what became of the album');
  assert.ok(!events.includes('MusicBrainz Info saved.'));
  await context.loadMusicBrainzReleaseCandidates(item.musicbrainz_release_candidates);
  const html = context.buildMusicBrainzAlbumProblemDetail(item);
  assert.match(text(html), /MusicBrainz action failed This album changed, so nothing was saved\.(?! Open)/);
  assert.doesNotMatch(html, /Open MusicBrainz Info again/);
  assert.doesNotMatch(html, / checked/);
  assert.match(saveButton(html), /disabled/);
  assert.deepEqual(requests.map(([method]) => method), ['GET', 'POST', 'PUT', 'GET']);
});

test('an undecided album without another label shows Data Correction Needed once', () => {
  const item = undecidedItem(['Data Correction Needed']);
  assert.equal(loadContext(item).context.buildMusicBrainzAlbumProblemDetail(item).match(/Data Correction Needed/g).length, 1);
  const other = undecidedItem();
  assert.doesNotMatch(loadContext(other).context.buildMusicBrainzAlbumProblemDetail(other), /Data Correction Needed/);
});

test('an album listed for a problem of its files shows its suggested releases under it, without a label for them', async () => {
  const row = { ...undecidedItem(['Missing year']), key: 'album-7', entity_kind: undefined };
  const { context } = loadContext(row);
  context.fetch = async () => ({ ok: true, json: async () => ({ suggestions: CANDIDATES }) });
  const opened = context.withRowMusicBrainzLabels(row, { key: 'album-7', problem_reasons: ['Missing year'], detail_loaded: true });

  await context.loadMusicBrainzReleaseCandidates(opened.musicbrainz_release_candidates);

  assert.match(context.buildMusicBrainzAlbumSectionsHtml(opened), /<strong>Lanterns Over Water<\/strong>/);
  assert.doesNotMatch(context.buildMusicBrainzLabelRowHtml(opened), /Data Correction Needed/);
});

test('suggested releases that cannot be read say so', async () => {
  const item = undecidedItem();
  const { context, events } = loadContext(item);
  context.fetch = async () => ({ ok: false, json: async () => ({}) });
  await context.loadMusicBrainzReleaseCandidates(item.musicbrainz_release_candidates);
  assert.match(context.buildMusicBrainzAlbumProblemDetail(item), /Unable to load the releases suggested for this album\./);
  assert.deepEqual(events, ['render']);
});

test('a candidate artist with a known Discogs page links to it beside its MusicBrainz page', () => {
  const { context } = loadContext(unlinkedItem());
  const table = (discogsUrl) => context.buildMusicBrainzIdentityTableHtml({
    rows: [{ mbid: GROUP, name: 'Harbor Field', url: `https://musicbrainz.org/artist/${GROUP}`, discogsUrl }],
    selectedMbid: null, ariaLabel: 'Artists', targetLabel: 'Artist',
  });
  assert.match(table('https://www.discogs.com/artist/4310'), /aria-label="Open Harbor Field on Discogs"/);
  assert.doesNotMatch(table(null), /Discogs/);
});
