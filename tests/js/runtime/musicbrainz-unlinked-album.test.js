// An album unlinked from MusicBrainz in Problematic Files (row 8): "Data Correction Needed", its suggested
// releases, and MusicBrainz Info to pick a match.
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

function loadContext(item, { saved = 'saved', allowed = true } = {}) {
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
    loadProblematicFiles: async () => events.push('reload'),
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
  context.openMusicBrainzAlbumInfo = async (albumKey) => { events.push(`info:${albumKey}`); return saved; };
  return { context, events };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
const pick = (context) => context.handleMusicBrainzArtistProblemEvent({
  type: 'click', preventDefault() {},
  target: { matches: () => false, closest: (selector) => (selector === '[data-musicbrainz-info-album]' ? { dataset: { musicbrainzInfoAlbum: 'lanterns' } } : null) },
});

test('an unlinked album shows Data Correction Needed, its suggested releases and MusicBrainz Info', () => {
  const item = unlinkedItem();
  const html = loadContext(item).context.buildMusicBrainzAlbumProblemDetail(item);

  assert.equal(html.match(/Data Correction Needed/g).length, 1, 'one label, in the label row');
  assert.match(html, /You unlinked this album from MusicBrainz, so no match is picked for it automatically\./);
  assert.match(html, /Suggested: <\/span><strong>Lanterns Over Water<\/strong><small>2004<\/small>/);
  assert.match(html, new RegExp(`https://musicbrainz\\.org/release-group/${GROUP}`));
  assert.match(html, /musicbrainz-identity-evidence">7 of 9 tracks agree</);
  assert.match(html, /<button[^>]*data-musicbrainz-info-album="lanterns"[^>]*>[\s\S]*?Pick a match in MusicBrainz Info/);
});

test('a suggested release links to MusicBrainz and, when known, to Discogs with the shared service badges', () => {
  const discogs = 'https://www.discogs.com/release/4310431';
  const item = unlinkedItem([
    { ...unlinkedItem().musicbrainz_unlinked.suggestions[0], discogs_url: discogs },
    { release_group_mbid: '00000000-0000-4000-8000-000000000432', title: 'Lanterns Live', year: 2006,
      musicbrainz_url: 'https://musicbrainz.org/release-group/00000000-0000-4000-8000-000000000432' },
  ]);
  const html = loadContext(item).context.buildMusicBrainzAlbumProblemDetail(item);
  const rows = html.split('musicbrainz-identity-line').slice(1);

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

test('with no suggestion yet the album still offers MusicBrainz Info, and no empty table', () => {
  const item = unlinkedItem([]);
  const html = loadContext(item).context.buildMusicBrainzAlbumProblemDetail(item);

  assert.match(html, /No match is suggested yet\./);
  assert.doesNotMatch(html, /Suggested: /);
  assert.match(html, /data-musicbrainz-info-album="lanterns"/);
});

test('picking a match opens MusicBrainz Info for the album, and a saved match reloads the list', async () => {
  const item = unlinkedItem();
  const { context, events } = loadContext(item);

  assert.equal(pick(context), true);
  await settle();

  assert.deepEqual(events, ['info:lanterns', 'reload']);
});

test('a closed MusicBrainz Info reloads nothing, and a reviewer without the permission gets no button', async () => {
  const item = unlinkedItem();
  const closed = loadContext(item, { saved: null });
  pick(closed.context);
  await settle();
  assert.deepEqual(closed.events, ['info:lanterns']);

  const html = loadContext(item, { allowed: false }).context.buildMusicBrainzAlbumProblemDetail(item);
  assert.doesNotMatch(html, /data-musicbrainz-info-album/);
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
  assert.match(html, /data-musicbrainz-info-album="lanterns"/);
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

test('suggested releases that cannot be read say so, and a saved match reads them anew', async () => {
  const item = undecidedItem();
  const { context, events } = loadContext(item);
  context.fetch = async () => ({ ok: false, json: async () => ({}) });
  await context.loadMusicBrainzReleaseCandidates(item.musicbrainz_release_candidates);
  assert.match(context.buildMusicBrainzAlbumProblemDetail(item), /Unable to load the releases suggested for this album\./);

  pick(context);
  await settle();
  assert.deepEqual(events, ['render', 'info:lanterns', 'reload']);
  assert.equal(context.state.utility.musicBrainzReleaseCandidates, null);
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
