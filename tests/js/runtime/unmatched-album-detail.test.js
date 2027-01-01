// Problematic Files' detail of an album matched with no release (runtime/unmatched-album-detail.js): what it compares,
// suggests and looked at, and what Apply sends. The suggestions are the server's (services/album_suggested_matches.py).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));
const IDENTITY = '/api/musicbrainz/albums/identity';
const RELEASE = '11111111-1111-4111-8111-111111111111';
const GROUP = '22222222-2222-4222-8222-222222222222';
const url = (kind, mbid) => `https://musicbrainz.org/${kind}/${mbid}`;
const row = (number, title, remote, change = null) => ({ key: `file-${number}`, position: String(number), title, seconds: 200, remote_title: remote, remote_seconds: 200, change });
const RENAMED = { finding: 'rename', paired: 2, lengths: 2, rows: [row(1, 'Cedar Lantern', 'Cedar Lantern'),
  row(2, 'Harbour Bell', 'Bell of the Harbour', { field: 'title', old: 'Harbour Bell', new: 'Bell of the Harbour' })] };
const fitting = (change = {}) => ({ reference: url('release', RELEASE), url: url('release', RELEASE), release_mbid: RELEASE, title: 'Harbour Lights', artist: 'Harbourline',
  year: '1998', track_count: 2, evidence: ['All 2 lengths', 'Artist'], comparison: RENAMED, titles_proven_by: null, ...change });
const GROUP_ONLY = { reference: url('release-group', GROUP), url: url('release-group', GROUP), release_mbid: null, title: 'Harbour Nights', artist: 'Harbourline',
  year: '2001', track_count: null, evidence: ['Artist'], comparison: null, titles_proven_by: null };
const ACCEPTED = { [`POST ${IDENTITY}/verify`]: { status: 'ok', tracklist: { agrees: true } }, [`GET ${IDENTITY}`]: { revision: 'r1' },
  [`PUT ${IDENTITY}`]: { status: 'saved' }, [`PUT ${IDENTITY}/web-page/tag-source`]: { status: 'saved' } };
const text = (html) => html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/&#10003;/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

// ``answers``: by "METHOD path"; an Error's text is a refusal.
function open(matches, { item = {}, answers = ACCEPTED, allows = () => true, confirms = true } = {}) {
  const album = { key: 'musicbrainz-album:k1', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'k1', name: 'Harbour Lights', album_artist: 'Harbourline',
    problem_reasons: ['MBID: Album not found'], musicbrainz_resources: [], musicbrainz_matches: matches, ...item };
  const requests = [];
  const told = [];
  const page = { html: '' };
  const context = {
    console, ButtonComponent, URL, AlbumHavenCapabilities: { allows }, state: { utility: { problematicFiles: [album], selectedProblematicKey: album.key } },
    document: { getElementById: () => null, querySelector: () => null }, setTimeout: () => 1, clearTimeout: () => {},
    open: (...args) => told.push(['open', args[0]]),
    showToast: (message) => told.push(['toast', message]),
    loadProblematicFiles: async () => told.push(['reload']),
    getUtilityModalElements: () => ({ overlay: { hidden: false }, detail: { querySelector: () => ({ dataset: { albumLink: 'k1' } }) } }),
    musicBrainzCorrectionListItems: () => [], canRequestMusicBrainzLookups: () => true,
    showAppConfirmDialog: async (options) => { told.push(['confirm', options.message]); return confirms; },
    fetch: async (address, options = {}) => {
      const key = `${options.method || 'GET'} ${address.split('?')[0]}`;
      requests.push([key, options.body ? JSON.parse(options.body) : null]);
      const body = answers[key];
      return body instanceof Error ? { ok: false, status: 400, json: async () => ({ detail: body.message }) } : { ok: true, status: 200, json: async () => structuredClone(body ?? {}) };
    },
  };
  context.window = context;
  vm.createContext(context);
  for (const file of ['markup-format-helpers', 'alert-components', 'compact-data-table', 'problematic-detail-builders', 'album-details-components', 'album-research',
    'utility-list-builders', 'album-page-link', 'unmatched-album-detail', 'musicbrainz-album-info', 'musicbrainz-contributions']) {
    vm.runInContext(fs.readFileSync(path.join(repoRoot, `music_app/static/js/runtime/${file}.js`), 'utf8'), context, { filename: file });
  }
  const draw = () => { page.html = context.buildMusicBrainzAlbumSectionsHtml(album) + context.buildMatchedAlbumLinkHtml(album); };
  context.renderProblematicFiles = draw;
  draw();
  const send = async (type, selector, value) => {
    const dataset = { openMusicbrainzUrl: value };
    const handled = context.handleMusicBrainzArtistProblemEvent({ type, preventDefault() {}, target: { value, matches: (asked) => asked === selector,
      closest: (asked) => (asked === selector || asked === '[data-unmatched-album]' ? { dataset } : null) } });
    for (let turn = 0; turn < 20; turn += 1) await new Promise((resolve) => { setImmediate(resolve); });
    return handled;
  };
  return { album, context, requests, told, page, shown: () => text(page.html), pick: (reference) => send('change', '[data-detail-suggestion]', reference),
    apply: () => send('click', '[data-album-match-apply]'), press: send };
}

test('the best suggestion is compared first: each row says what is proposed, the evidence stands beside the release', () => {
  const { page, shown } = open([fitting(), GROUP_ONLY]);
  assert.match(shown(), /^Compared with Harbour Lights Same lengths in place; MusicBrainz has other titles for these tracks\./);
  assert.match(shown(), /Track title: Harbour Bell → Bell of the Harbour/);
  assert.match(shown(), /Harbour Lights Harbourline · 1998 · 2 tracks Evidence All 2 lengths Artist/);
  const order = ['Compared with', 'Suggested', 'Connect it yourself', 'Search for it:', 'What was looked at', 'Apply'].map((part) => shown().indexOf(part));
  assert.deepEqual(order, [...order].sort((left, right) => left - right));
  assert.ok(order.every((place) => place >= 0));
  assert.match(page.html, /<details[^>]*utility-detail-looked-at[^>]* open|<details[^>]* open[^>]*utility-detail-looked-at/);
  assert.match(shown(), /Look up again Add to MusicBrainz Apply$/);
  assert.equal(page.html.match(/ui-button--primary/g).length, 1, 'one solid button');
  assert.doesNotMatch(shown(), /Keep my titles|Rename my tracks/);
});

test('picking another suggestion compares that one, without a request', async () => {
  const panel = open([fitting(), GROUP_ONLY]);
  assert.equal(await panel.pick(GROUP_ONLY.reference), true);
  assert.doesNotMatch(panel.shown(), /Compared with/, 'no edition of it is known to fit');
  assert.match(panel.page.html, new RegExp(`value="${GROUP_ONLY.reference}" checked`));
  assert.deepEqual(panel.requests, []);
});

test('"Fix titles on MusicBrainz" is offered only where another source lists the album\'s own titles', async () => {
  assert.doesNotMatch(open([fitting()]).shown(), /Fix titles/);
  const proven = { titles_proven_by: { site: 'Discogs', url: 'https://www.discogs.com/release/77' } };
  const panel = open([fitting(proven)]);
  assert.match(panel.shown(), /Discogs It lists this album with your titles/);
  assert.match(panel.page.html, /<a class="ui-external-link ui-external-link--discogs" href="https:\/\/www\.discogs\.com\/release\/77"/);
  const shop = open([fitting({ titles_proven_by: { site: 'shop.example', url: 'https://shop.example/a' } })]);
  assert.match(shop.page.html, /<li><a class="album-details-service-link [^>]*href="https:\/\/shop\.example\/a"[^>]*>[\s\S]*?shop\.example<\/span><\/a>/);
  assert.match(panel.shown(), /Look up again Fix titles on MusicBrainz Add to MusicBrainz Apply$/);
  assert.match(panel.page.html, new RegExp(`data-open-musicbrainz-url="${url('release', RELEASE)}/edit"`));
  await panel.press('click', '[data-open-musicbrainz-url]', `${url('release', RELEASE)}/edit`);
  assert.deepEqual(panel.told, [['open', `${url('release', RELEASE)}/edit`]]);
  assert.doesNotMatch(open([fitting({ ...proven, comparison: { ...RENAMED, finding: 'reorder' } })]).shown(), /Fix titles/);
});

test('Apply connects the release, then corrects the tags from it, and reads the list again', async () => {
  const panel = open([fitting()]);
  await panel.apply();
  assert.deepEqual(panel.requests, [[`POST ${IDENTITY}/verify`, { album_key: 'k1', reference: url('release', RELEASE) }], [`GET ${IDENTITY}`, null],
    [`PUT ${IDENTITY}`, { album_key: 'k1', revision: 'r1', reference: url('release', RELEASE) }],
    [`PUT ${IDENTITY}/web-page/tag-source`, { album_key: 'k1', source: 'musicbrainz', reference: RELEASE }]]);
  assert.match(panel.told[0][1], /each change can be undone in the Edits Queue/);
  assert.deepEqual(panel.told[1], ['reload']);
});

test('a release with nothing to change is only connected', async () => {
  const panel = open([GROUP_ONLY]);
  await panel.apply();
  assert.ok(!panel.requests.some(([key]) => key.endsWith('/tag-source')));
  assert.deepEqual(panel.told, [['toast', 'Connected to this MusicBrainz release.'], ['reload']]);
});

test('another number of tracks is asked about first, and a No changes nothing', async () => {
  const answers = { ...ACCEPTED, [`POST ${IDENTITY}/verify`]: { status: 'ok', tracklist: { agrees: false, local_count: 2, remote_count: 3 } } };
  const refused = open([fitting()], { answers, confirms: false });
  await refused.apply();
  assert.deepEqual(refused.told, [['confirm', 'This album has 2 tracks; the release lists 3.']]);
  assert.ok(!refused.requests.some(([key]) => key.startsWith('PUT')));
  const agreed = open([fitting()], { answers });
  await agreed.apply();
  assert.ok(agreed.requests.some(([key]) => key === `PUT ${IDENTITY}`));
});

test('a refusal says which of the two steps failed, and the button works again', async () => {
  const unconnected = open([fitting()], { answers: { ...ACCEPTED, [`PUT ${IDENTITY}`]: { status: 'changed' } } });
  await unconnected.apply();
  assert.match(unconnected.shown(), /This release was not applied The release could not be connected\. Try again shortly\./);
  const uncorrected = open([fitting()], { answers: { ...ACCEPTED, [`PUT ${IDENTITY}/web-page/tag-source`]: new Error('The tags are being written.') } });
  await uncorrected.apply();
  assert.match(uncorrected.shown(), /The release is connected, but your tags were not corrected\. The tags are being written\./);
  assert.doesNotMatch(uncorrected.page.html, /<button[^>]*(disabled[^>]*data-album-match-apply|data-album-match-apply[^>]*disabled)/);
});

test('what was looked at names the searches and links every other page with its site\'s badge', () => {
  const { page, shown } = open([], { item: { musicbrainz_edition_missing: { source: 'discogs_edition', discogs_url: 'https://www.discogs.com/release/77' },
    musicbrainz_research: { provider: 'claude', searches: 3, verdict: 'not_found', reason: 'Only a shop lists it.', check_note: 'Its lengths differ.', related: [
      { url: 'https://shop.example/a', site: 'shop.example' }, { url: 'http://shop.example/b', site: 'shop.example' },
      { url: 'https://harbourline.bandcamp.com/album/lights', site: 'Bandcamp', icon: '/static/images/icons/bandcamp-button-circle-aqua-64.png' },
      { url: 'https://www.discogs.com/release/78', site: 'Discogs', icon: '/static/images/icons/service-discogs.png' }] } } });
  assert.match(shown(), /Not found on the web Only a shop lists it\. Connect it yourself/, 'the decision says why, once');
  assert.match(shown(), /What was looked at \(7\) MusicBrainz No release fits this album Discogs It has this album 3 web searches by Claude Its lengths differ\. shop\.example \/a · Looked at, not proven to be this album shop\.example \/b · Looked at, not proven to be this album Bandcamp Looked at, not proven to be this album Discogs Looked at/);
  for (const address of ['https://shop.example/a', 'http://shop.example/b', 'https://harbourline.bandcamp.com/album/lights', 'https://www.discogs.com/release/78']) {
    assert.ok(page.html.includes(` href="${address}" target="_blank" rel="noopener noreferrer"`), address);
  }
  assert.match(page.html, /<img class="album-details-service-link__icon" src="\/static\/images\/icons\/bandcamp-button/);
  assert.match(page.html, /<a class="ui-external-link ui-external-link--discogs" href="https:\/\/www\.discogs\.com\/release\/78"/);
  assert.doesNotMatch(shown(), /Related pages|Not on MusicBrainz|Suggested|Apply/);
  assert.match(shown(), /Look up again Add to MusicBrainz$/);
  assert.match(page.html, /<button[^>]*(ui-button--primary[^>]*data-contribute="album_key"[^>]*data-contribute-value="k1")/, 'with no release to apply, adding it is the solid button');
  assert.equal(page.html.match(/data-contribute=/g).length, 1);
  assert.match(open([], { item: { problem_reasons: ['MBID: Match not confirmed'] } }).shown(), /MusicBrainz No release is certain$/);
});

test('without a release that has the songs the detail says none was found', () => {
  const none = /No matching album or edition was found on MusicBrainz\./;
  const { page, shown } = open([]);
  assert.match(shown(), none);
  assert.doesNotMatch(page.html, /data-detail-suggestion|data-album-match-apply/);
  assert.doesNotMatch(open([fitting()]).shown(), none);
  assert.doesNotMatch(open(undefined).shown(), none, 'not before the suggestions are read');
});

test('two editions of one album are told apart and each can be picked', async () => {
  const japanese = fitting({ reference: url('release', GROUP), url: url('release', GROUP), release_mbid: GROUP, track_count: 3, edition: ['Japan', 'CD', 'bonus track'] });
  const panel = open([fitting({ edition: ['Sweden', 'Vinyl'] }), japanese]);
  assert.match(panel.shown(), /Harbourline · 1998 · Sweden · Vinyl · 2 tracks/);
  assert.match(panel.shown(), /Harbourline · 1998 · Japan · CD · bonus track · 3 tracks/);
  await panel.pick(japanese.reference);
  await panel.apply();
  assert.equal(panel.requests[0][1].reference, japanese.reference);
});

test('an account that may not connect sees the comparison and no button that would be refused', () => {
  const { page, shown } = open([fitting()], { allows: () => false });
  assert.match(shown(), /Compared with Harbour Lights/);
  assert.doesNotMatch(page.html, /data-album-match-apply|data-album-link=|data-contribute=/);
});

test('until the suggestions are read nothing can be applied, and an album with a certain match keeps its own panel', () => {
  const unread = open(undefined, { item: { musicbrainz_unlinked: { album_key: 'k1', suggestions: [{ title: 'Harbour Lights', year: 1998, tracks_agree: 2, track_count: 2,
    musicbrainz_url: url('release-group', GROUP) }] } } });
  assert.match(unread.page.html, /<button[^>]*(disabled[^>]*data-album-match-apply|data-album-match-apply[^>]*disabled)/);
  assert.doesNotMatch(open(undefined, { item: { problem_reasons: ['MBID: Missing tracks'] } }).page.html, /data-unmatched-album/);
});

const drawn = (html, part) => html.split(part).length - 1;

test('the panel of connected resources stands once in every album\'s detail', () => {
  const unmatched = open([fitting()]);
  const matched = open(undefined, { item: { problem_reasons: ['MBID: Missing tracks'] } });
  // An unlinked album may name its key there alone.
  const unlinked = open([], { item: { musicbrainz_album_key: undefined, problem_reasons: [], musicbrainz_unlinked: { album_key: 'k1', suggestions: [] } } });
  for (const { page } of [unmatched, matched, unlinked]) assert.equal(drawn(page.html, 'data-album-link='), 1);
  assert.match(unmatched.shown(), /Connect it yourself/);
  assert.match(unlinked.shown(), /Connect it yourself/);
  assert.doesNotMatch(matched.shown(), /Connect it yourself/);
  assert.equal(drawn(unmatched.context.buildMusicBrainzAlbumSectionsHtml(unmatched.album), 'data-album-link='), 1, 'inside its detail');
  assert.equal(drawn(matched.context.buildMusicBrainzAlbumSectionsHtml(matched.album), 'data-album-link='), 0, 'under its sections');
  // Both details place it by the same function.
  const source = fs.readFileSync(path.join(repoRoot, 'music_app/static/js/runtime/utility-list-builders.js'), 'utf8');
  assert.match(source, /\$\{buildMatchedAlbumLinkHtml\(album\)\}/);
  assert.match(source, /\$\{buildMatchedAlbumLinkHtml\(item\)\}/);
  assert.equal(drawn(source, 'buildAlbumLinkHtml('), 1);
});

test('the resources an unmatched album reads bring its suggestions: its detail is drawn whole, the panel in the same form', async () => {
  const resource = { title: 'Harbour Lights', site: 'pages.example', url: 'https://pages.example/a', removable: true };
  const panel = open(undefined, { item: { musicbrainz_resources: undefined },
    answers: { [`GET ${IDENTITY}/web-page`]: { state: null, resources: [resource], matches: [fitting()] } } });
  const kept = [];
  const shownPanel = { dataset: { albumLink: 'k1' }, contains: () => false, set innerHTML(_html) { kept.push('panel alone'); } };
  panel.context.getUtilityModalElements = () => ({ overlay: { hidden: false }, detail: { querySelector: () => shownPanel } });
  assert.doesNotMatch(panel.shown(), /Compared with/);
  panel.context.followAlbumLink(panel.album);
  for (let turn = 0; turn < 20; turn += 1) await new Promise((resolve) => { setImmediate(resolve); });
  assert.equal(panel.requests.length, 1);
  assert.deepEqual(kept, []);
  assert.match(panel.shown(), /^Compared with Harbour Lights .*Connected Resources .*pages\.example.* Connect it yourself /);
  assert.equal(drawn(panel.page.html, 'data-album-link='), 1);
  assert.equal(drawn(panel.page.html, 'ui-button--primary'), 1);
});

test('a wrong cover beside other labels adds no second solid button and no second line of searches', () => {
  const cover = 'Cover looks wrong';
  const solid = (panel) => panel.page.html.match(/<button[^>]*ui-button--primary[^>]*>/g) || [];
  const unmatched = open([fitting()], { item: { problem_reasons: ['MBID: Album not found', cover] } });
  assert.equal(solid(unmatched).length, 1);
  assert.match(solid(unmatched)[0], /data-album-match-apply/);
  assert.equal(drawn(unmatched.shown(), 'Search for it:'), 1);
  const edition = open(undefined, { item: { problem_reasons: ['MBID: Edition missing on MusicBrainz', cover] } });
  assert.equal(solid(edition).length, 1);
  assert.match(solid(edition)[0], /data-contribute="album_key"/);
  // Where no other part has one it is the cover's, and connecting a page is the hollow one.
  const alone = open(undefined, { item: { problem_reasons: ['MBID: Missing tracks', cover] } });
  assert.equal(solid(alone).length, 1);
  assert.match(solid(alone)[0], /data-open-problematic-cover-lookup/);
  const connects = (panel) => panel.page.html.match(/<button[^>]*data-detail-link-connect[^>]*>/g);
  for (const panel of [unmatched, edition, alone]) {
    assert.equal(connects(panel).length, 3);
    for (const button of connects(panel)) assert.match(button, /ui-button--secondary/);
  }
  for (const { page } of [unmatched, edition, alone]) assert.equal(drawn(page.html, 'data-open-problematic-cover-lookup'), 1);
  // Beside problems of the files, whose own Apply is the solid one.
  assert.doesNotMatch(alone.context.buildMusicBrainzAlbumSectionsHtml(alone.album, { beside: true }), /ui-button--primary/);
});
