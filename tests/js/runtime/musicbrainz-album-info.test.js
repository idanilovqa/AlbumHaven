const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));
const GROUP = '11111111-1111-4111-8111-111111111111';
const RELEASE = '22222222-2222-4222-8222-222222222222';
const BAND = '55555555-5555-4555-8555-555555555555';
const PREVIOUS = '77777777-7777-4777-8777-777777777777';

function loadContext({ responses = {} } = {}) {
  const requests = [];
  const dialogs = [];
  const toasts = [];
  const context = {
    console, ButtonComponent, JSON, Promise, setTimeout, clearTimeout,
    state: { status: { allowed_actions: { 'catalogue.enrichment.request': true } } },
    document: { getElementById: () => null, querySelector: () => null },
    AlbumHavenCapabilities: { allows: (action) => action === 'library.album_identity.edit' },
    showToast: (message, severity) => toasts.push([severity, message]),
    buildAlbumServiceLinkHtml: ({ url, name }) => `<a class="album-details-service-link" href="${url}">${name}</a>`,
    confirms: [], confirmAnswer: true,
    showAppConfirmDialog: async (options) => { context.confirms.push(options); return context.confirmAnswer; },
    open: (...page) => { context.opened = page; },
    showAppFormDialog: (options) => { dialogs.push(options); return Promise.resolve(context.dialogAnswer ?? null); },
    fetch: async (url, options = {}) => {
      const method = options.method || 'GET';
      requests.push([method, url, options.body ? JSON.parse(options.body) : undefined]);
      const response = responses[`${method} ${url}`] || { status: 200, body: {} };
      return { ok: response.status < 400, status: response.status, json: async () => response.body };
    },
  };
  context.window = context;
  vm.createContext(context);
  for (const file of [
    'music_app/static/js/runtime/markup-format-helpers.js',
    'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/compact-data-table.js',
    'music_app/static/js/runtime/utility-list-builders.js',
    'music_app/static/js/runtime/problematic-detail-builders.js',
    'music_app/static/js/runtime/musicbrainz-lookups.js',
    'music_app/static/js/runtime/album-research.js',
    'music_app/static/js/runtime/discogs-information.js',
    'music_app/static/js/runtime/album-page-link.js',
    'music_app/static/js/runtime/musicbrainz-album-info.js',
  ]) {
    vm.runInContext(read(file), context, { filename: file });
  }
  return { context, requests, dialogs, toasts };
}

const IDENTITY = { artist_mbid: BAND, name: 'Harbourline', disambiguation: 'Swedish trio', decision_source: 'automatic' };
const RELEASE_ROW = { state: 'release', release_group_mbid: GROUP, release_mbid: RELEASE, title: 'Harbour Lights',
  year: 1998, decision_source: 'automatic' };
const info = (extra = {}) => ({ album: { album_key: 'k1', title: 'Harbour Lights', artist: 'Harbourline' },
  identity: null, release: null, unlinked: false, discogs_release: null, suggestions: [], revision: 'r1', ...extra });
// The form's own nodes; ``parts``: those of each of its three link fields. ``reference``: the MusicBrainz field's input.
const LINK_KINDS = ['musicbrainz-album', 'discogs-release', 'web-page'];
const formNodes = (node, reference) => {
  const parts = Object.fromEntries(LINK_KINDS.map((kind) => [kind, { input: kind === 'musicbrainz-album' ? reference : { value: '' },
    '[data-detail-link-connect]': { setAttribute() {}, removeAttribute() {} }, '[data-detail-link-open]': node(), '[data-detail-link-helper]': node() }]));
  return { parts, '[data-musicbrainz-info-reference]': reference, '[data-musicbrainz-info-result]': node(), '[data-musicbrainz-info-discogs]': node(),
    '[data-album-remote-resources]': node(), ...Object.fromEntries(LINK_KINDS.map((kind) => [`[data-detail-link-field="${kind}"]`,
      { querySelector: (selector) => parts[kind][selector] }])) };
};
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/&#39;/g, "'").replace(/\s+/g, ' ').trim();

// MusicBrainz Info verifies with its own client, so it is offered while no lookup can run (enrichment off)
// and the Search items, which start one, are not.
test('the album menu offers MusicBrainz Info also while no lookup can run, worded by what the page holds, asking nothing', () => {
  for (const [album, editable, expected] of [
    [{ key: 'k1' }, true, 'Add MusicBrainz Release Group ID'],
    [{ key: 'k1', has_musicbrainz_id: true }, true, 'Edit MusicBrainz ID'],
    // An opened album names its release; a card's own mark, set by a save, goes first.
    [{ key: 'k1', musicbrainz_release: { release_group_mbid: GROUP } }, true, 'Edit MusicBrainz ID'],
    [{ key: 'k1', has_musicbrainz_id: false, musicbrainz_release: { release_group_mbid: GROUP } }, true,
      'Add MusicBrainz Release Group ID'],
    [{ key: 'k1', has_musicbrainz_id: true }, false, null],
    [{ has_musicbrainz_id: true }, true, null],
  ]) {
    const { context, requests } = loadContext();
    context.AlbumHavenCapabilities = { allows: (action) => editable && action === 'library.album_identity.edit' };
    const html = [...context.buildAlbumMenuMusicBrainzInfoItems(album)].join('');
    assert.doesNotMatch(html, /musicbrainz-search/, 'no Search items while no lookup can run');
    if (expected) {
      assert.match(html, new RegExp(`data-album-card-action="musicbrainz-album-info">${expected}<`));
    } else {
      assert.equal(html, '');
    }
    assert.deepEqual(requests, []);
  }
});

test('a save from an album\'s menu words that album\'s next menu', async () => {
  const album = { key: 'k1' };
  for (const [change, expected] of [[{ reference: GROUP }, true], [{ clear: true }, false]]) {
    const { context } = loadContext({ responses: {
      'GET /api/musicbrainz/albums/identity?album_key=k1': { status: 200, body: info() } } });
    context.wireMusicBrainzAlbumInfo = () => () => change;
    context.showAppFormDialog = async (options) => {
      options.onMount({}, {});
      await options.onSubmit();
      return 'saved';
    };
    await context.openMusicBrainzAlbumInfo('k1', album);
    assert.equal(album.has_musicbrainz_id, expected);
  }
});

test('MusicBrainz Info says where the look-up by sound found nothing or several, and nothing before one was made', () => {
  const { context } = loadContext();
  const shown = (sound) => text(context.buildMusicBrainzAlbumInfoHtml(info({ sound })));
  assert.match(shown('not_found'), /Not found by sound/);
  assert.match(shown('several_releases'), /Several different songs found by sound/);
  for (const other of [null, 'suggested', 'nothing_new']) assert.doesNotMatch(shown(other), /by sound/);
});

test('S1: a matched album shows its release and the band it belongs to, each a MusicBrainz link', () => {
  const html = loadContext().context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY, release: RELEASE_ROW }));
  assert.match(text(html), /^MusicBrainz MusicBrainz release group or release /);
  assert.match(html, new RegExp(`value="${RELEASE}"`));
  assert.match(text(html), /Release Harbour Lights 1998 Artist Harbourline Swedish trio/);
  assert.match(html, new RegExp(`href="https://musicbrainz.org/release/${RELEASE}"`));
  assert.match(html, new RegExp(`href="https://musicbrainz.org/artist/${BAND}"`));
  assert.doesNotMatch(html, /on-page-alert/);
});

test('an album with a release and no artist of its own names every artist the release credits', () => {
  const { context } = loadContext();
  const credits = [{ name: 'Tidewater', artist_mbid: BAND, artist_name: 'Tidewater Signal', join_phrase: ' & ' },
    { name: 'Ada North', artist_mbid: PREVIOUS, artist_name: 'Ada North', join_phrase: '' }];
  const html = context.buildMusicBrainzAlbumInfoHtml(info({ release: RELEASE_ROW, credits }));
  assert.match(text(html), /Artist Tidewater Signal &amp; Ada North/);
  assert.doesNotMatch(text(html), /No MusicBrainz artist match was found/);
  assert.match(html, new RegExp(`href="https://musicbrainz.org/artist/${BAND}"`));
  assert.match(html, new RegExp(`href="https://musicbrainz.org/artist/${PREVIOUS}"`));
  // The album's own artist comes first; a release crediting nobody known leaves the plain line.
  const own = text(context.buildMusicBrainzAlbumInfoHtml(info({ release: RELEASE_ROW, identity: IDENTITY, credits })));
  assert.match(own, /Artist Harbourline Swedish trio/);
  assert.doesNotMatch(own, /Tidewater Signal/);
  assert.match(text(context.buildMusicBrainzAlbumInfoHtml(info({ release: RELEASE_ROW, credits: [] }))),
    /No MusicBrainz artist match was found/);
});

test('S2: an unmatched album says so in the compact info note and keeps its band line', () => {
  const html = loadContext().context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY }));
  assert.match(text(html), /^Add MusicBrainz release/);
  assert.match(html, /on-page-alert on-page-alert--info on-page-alert--compact/);
  assert.match(text(html), /No release group matched this album/);
  assert.match(text(html), /Artist Harbourline Swedish trio/);
  assert.match(html, /value=""/);
});

test('S2b: stored candidates are a stacked identity table under a sub-heading, and no band is named', () => {
  const html = loadContext().context.buildMusicBrainzAlbumInfoHtml(info({ suggestions: [
    { release_group_mbid: GROUP, title: 'Harbour Lights', year: 1998, title_agrees: true, tracks_agree: 8, track_count: 8 },
    { release_group_mbid: RELEASE, title: 'Harbour Lights Live', year: 2001, title_agrees: false, tracks_agree: 5, track_count: 8 },
  ] }));
  assert.match(text(html), /No MusicBrainz artist match was found Candidate release groups/);
  assert.match(html, /data-cdt-mobile="stack"/);
  assert.match(text(html), /Title and 8 tracks agree/);
  assert.match(text(html), /5 of 8 tracks agree/);
  assert.match(html, /aria-label="MusicBrainz release group candidates"/);
  assert.match(html, new RegExp(`ui-external-link--icon-only" href="https://musicbrainz.org/release-group/${GROUP}"`));
});

// The page the MusicBrainz field's badge opens; '' while it shows none.
const openedPage = (html) => html.match(/data-musicbrainz-info-reference="1">\s*<span class="search-field-action" data-detail-link-open>(?:<a [^>]*href="([^"]*)")?/)[1] || '';

test('the field\'s link opens the page of what its ID is, and a bare ID of unknown kind opens none', () => {
  const { context } = loadContext();
  const shown = (release, value) => context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY, release }), value);
  assert.equal(openedPage(shown(RELEASE_ROW)), `https://musicbrainz.org/release/${RELEASE}`);
  assert.equal(openedPage(shown({ ...RELEASE_ROW, state: 'release_group', release_mbid: null })),
    `https://musicbrainz.org/release-group/${GROUP}`);
  // A typed ID the app has not verified: no page is guessed, and nothing stands there to press.
  assert.equal(openedPage(shown(RELEASE_ROW, PREVIOUS)), '');
  assert.equal(openedPage(shown(null, PREVIOUS)), '');
  // A pasted page address names its own kind.
  assert.equal(openedPage(shown(null, `https://musicbrainz.org/release/${RELEASE}?x=1`)), `https://musicbrainz.org/release/${RELEASE}`);
  assert.equal(openedPage(shown(null, `musicbrainz.org/release-group/${GROUP}`)), `https://musicbrainz.org/release-group/${GROUP}`);
});

test('typing keeps the link honest: the stored ID keeps its kind, another bare ID waits for its answer', async () => {
  const { context } = loadContext({ responses: { 'POST /api/musicbrainz/albums/identity/verify': { status: 200, body: {
    status: 'ok', entity: 'release', title: 'Other', year: 2001, credits: [], release_group_mbid: GROUP, release_mbid: PREVIOUS,
    tracklist: { agrees: true }, artist_line: { case: 'belongs', previous: null } } } } });
  const handlers = {};
  const node = () => ({ textContent: '', innerHTML: '', classList: { toggle: () => {} } });
  const input = { value: RELEASE };
  const nodes = formNodes(node, input);
  const timers = [];
  context.setTimeout = (run) => timers.push(run);
  context.clearTimeout = () => {};
  context.wireMusicBrainzAlbumInfo({ querySelector: (selector) => nodes[selector],
    addEventListener: (name, handler) => { (handlers[name] ||= []).push(handler); } },
  { setSubmitEnabled: () => {} }, info({ identity: IDENTITY, release: RELEASE_ROW }), 'k1');
  const link = () => /href="([^"]*)"/.exec(nodes.parts['musicbrainz-album']['[data-detail-link-open]'].innerHTML)?.[1] || '';
  const type = (value) => { input.value = value; handlers.input.forEach((handler) => handler({ target: input })); };
  type(PREVIOUS);
  assert.equal(link(), '', 'not verified yet: no page');
  timers.pop()();
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.equal(link(), `https://musicbrainz.org/release/${PREVIOUS}`, 'verified as a release');
  type(RELEASE);
  assert.equal(link(), `https://musicbrainz.org/release/${RELEASE}`, 'the stored release again');
});

test('S7: a stored Discogs release has its own sheet, and "Matches on" names only what was compared', () => {
  const { context } = loadContext();
  const shown = (extra) => context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY, discogs_release: { id: 4242, title: 'Harbour Lights', year: '1998', ...extra } }));
  const html = shown({ labels: [{ name: 'Pier Records', catno: 'PR 7' }, { name: 'Lantern', catno: null }], formats: ['2 × CD'], country: 'Sweden',
    matches_on: ['Track titles', 'Track lengths'] });
  assert.match(text(html), /Discogs Discogs release Connect Release Harbour Lights 1998 Label Pier Records PR 7 Lantern Format 2 × CD Country Sweden Matches on Track titles Track lengths Remote resources/);
  assert.match(html, /href="https:\/\/www.discogs.com\/release\/4242"/);
  // A fact nobody knows has no row.
  assert.match(text(shown({ labels: [], formats: [], country: null, matches_on: [] })), /Discogs release Connect Release Harbour Lights 1998 Remote resources/);
  assert.match(text(context.buildMusicBrainzAlbumInfoHtml(info())), /Discogs Discogs release Connect Remote resources/, 'nothing known: the field alone');
});

test('the MusicBrainz and Discogs sections fold by their headings, the chevron first, and the sheets are the shared table', () => {
  const html = loadContext().context.buildMusicBrainzAlbumInfoHtml(info({ release: RELEASE_ROW, identity: IDENTITY, discogs_release: { id: 4242, title: 'Harbour Lights' } }));
  const folds = [...html.matchAll(/<details class="utility-section-fold" open><summary class="utility-section-heading"><svg class="utility-section-fold__chevron".*?<\/svg><h4 class="utility-detail-section-title">(.*?)<\/h4><span class="gallery-divider__line"/g)];
  assert.deepEqual(folds.map(([, name]) => name), ['MusicBrainz', 'Discogs']);
  assert.equal(html.match(/<div class="fact-sheet"><div class="compact-data-table"/g).length, 2);
});

test('a verified reference names what saving changes for this album', () => {
  const { context } = loadContext();
  const credits = [{ name: 'Harbourline', artist_mbid: BAND, artist_name: 'Harbourline', join_phrase: '' }];
  const line = (artistLine) => text(context.buildMusicBrainzInfoVerifiedHtml({
    status: 'ok', entity: 'release', title: 'Harbour Lights', year: 1998, credits, release_group_mbid: GROUP,
    release_mbid: RELEASE, tracklist: { local_count: 8, remote_count: 8, agrees: true }, artist_line: artistLine }));
  assert.match(line({ case: 'will_belong', previous: null }), /This album will now belong to Harbourline$/);
  assert.match(line({ case: 'belongs', previous: null }), /^Release Harbour Lights 1998 Artist Harbourline$/);
  assert.match(line({ case: 'no_artist', previous: null }), /Artist No MusicBrainz artist match was found$/);
  assert.match(line({ case: 'will_change', previous: { artist_mbid: PREVIOUS, name: 'Harbourline (UK)' } }),
    /This album will change ownership from Harbourline \(UK\) to Harbourline$/);
  const differs = text(context.buildMusicBrainzInfoVerifiedHtml({
    status: 'ok', entity: 'release', title: 'Harbour Lights', year: 1998, credits, release_group_mbid: GROUP,
    release_mbid: RELEASE, tracklist: { local_count: 7, remote_count: 9, agrees: false },
    artist_line: { case: 'belongs', previous: null } }));
  assert.match(differs, /This album has 7 tracks; the release lists 9/);
});

test('the window opens as a wide form', async () => {
  const { context, dialogs } = loadContext({ responses: {
    'GET /api/musicbrainz/albums/identity?album_key=k1': { status: 200, body: info() } } });
  await context.openMusicBrainzAlbumInfo('k1');
  assert.equal(dialogs[0].width, 'wide');
  assert.equal(dialogs[0].mode, undefined, 'a form with Save, not a reading form');
});

test('opening reads once into a phone-sheet dialog, and Cancel writes nothing', async () => {
  const { context, requests, dialogs } = loadContext({ responses: {
    'GET /api/musicbrainz/albums/identity?album_key=k1': { status: 200, body: info({ identity: IDENTITY, release: RELEASE_ROW }) },
  } });
  await context.openMusicBrainzAlbumInfo('k1');

  assert.deepEqual(requests.map(([method, url]) => `${method} ${url}`), ['GET /api/musicbrainz/albums/identity?album_key=k1']);
  const [dialog] = dialogs;
  assert.equal(dialog.title, 'MusicBrainz Info');
  assert.equal(dialog.submitLabel, 'Save');
  assert.equal(dialog.phoneSheet, true);
  assert.equal(dialog.submitEnabled, false, 'nothing to save before a change');
});

test('a save asks for the look ups at once, so the look up an unlinked album starts shows its card', async () => {
  const { context, requests, toasts } = loadContext({ responses: {
    'GET /api/musicbrainz/albums/identity?album_key=k1': { status: 200, body: info({ identity: IDENTITY, release: RELEASE_ROW }) },
    'GET /api/musicbrainz/lookups': { status: 200, body: { batches: [{ batch_id: 4, finished_at: null, total: 1 }] } } } });
  context.renderCoverLookupDrawer = () => {};
  context.dialogAnswer = 'saved';
  await context.openMusicBrainzAlbumInfo('k1');
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(toasts, [['success', 'MusicBrainz Info saved.']]);
  assert.equal(requests.at(-1)[1], '/api/musicbrainz/lookups');
  assert.equal(context.getMusicBrainzLookupBatches()[0].batch_id, 4);
});

test('emptying the ID says that the look up it starts runs, and nothing says so while none can run', async () => {
  for (const [available, expected] of [
    [true, [['success', 'MusicBrainz Info saved.'],
      ['info', 'Searching MusicBrainz for the album. The result appears in notifications.']]],
    [false, [['success', 'MusicBrainz Info saved.']]],
  ]) {
    const { context, requests, toasts } = loadContext({ responses: {
      'GET /api/musicbrainz/albums/identity?album_key=k1': { status: 200, body: info({ identity: IDENTITY, release: RELEASE_ROW }) },
      'PUT /api/musicbrainz/albums/identity': { status: 200, body: { status: 'saved' } } } });
    vm.runInContext(`musicBrainzLookups.lookupsAvailable = ${available};`, context);
    context.wireMusicBrainzAlbumInfo = () => () => ({ clear: true });
    context.showAppFormDialog = async (options) => { options.onMount({}, {}); return options.onSubmit(); };
    assert.equal(await context.openMusicBrainzAlbumInfo('k1'), 'saved');
    assert.deepEqual(toasts, expected);
    assert.equal(requests.at(-1)[1], '/api/musicbrainz/lookups', 'the card is read either way');
  }
});

test('save sends the album, its revision and the typed reference, and a stale album reads as a refusal', async () => {
  const path = '/api/musicbrainz/albums/identity';
  const { context, requests } = loadContext({ responses: { [`PUT ${path}`]: { status: 409, body: {
    detail: 'This album changed, so nothing was saved. Open MusicBrainz Info again.' } } } });
  await assert.rejects(context.saveMusicBrainzAlbumInfo('k1', 'r1', { reference: RELEASE }), /This album changed/);
  assert.deepEqual(requests.at(-1), ['PUT', path, { album_key: 'k1', revision: 'r1', reference: RELEASE }]);

  const cleared = loadContext({ responses: { [`PUT ${path}`]: { status: 200, body: { status: 'saved' } } } });
  assert.equal(await cleared.context.saveMusicBrainzAlbumInfo('k1', 'r1', { clear: true }), 'saved');
  assert.deepEqual(cleared.requests.at(-1)[2], { album_key: 'k1', revision: 'r1', clear: true });
});

// Bounded interaction: a keystroke in the field updates only the modal's own nodes and keeps one pending
// verify, however many artists the last verified release credited.
test('bounded: a keystroke in MusicBrainz Info costs the same for one credited artist or many', async () => {
  const { measureScalePair, createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const { context } = loadContext();
  const keystroke = async (credits) => {
    const counter = createInteractionCounter();
    const handlers = {};
    const node = (extra = {}) => ({
      textContent: '', classList: { toggle: () => {} }, ...extra,
      set innerHTML(html) { counter.count('domMutations'); counter.count('markupBytes', html.length); },
    });
    const input = { value: '' };
    const nodes = formNodes(node, input);
    // A query in the field is counted as one in the form is.
    const fieldQuery = nodes['[data-detail-link-field="musicbrainz-album"]'].querySelector;
    nodes['[data-detail-link-field="musicbrainz-album"]'].querySelector = (selector) => { counter.count('domQueries'); return fieldQuery(selector); };
    const content = {
      querySelector: (selector) => { counter.count('domQueries'); return nodes[selector]; },
      addEventListener: (name, handler) => { counter.count('listeners'); (handlers[name] ||= []).push(handler); },
    };
    context.setTimeout = () => { counter.count('timers'); return 1; };
    context.clearTimeout = () => {};
    const dialog = { setSubmitEnabled: () => counter.count('outputEmissions') };
    context.wireMusicBrainzAlbumInfo(content, dialog, info({ identity: IDENTITY, release: RELEASE_ROW }), 'k1');
    // The field last showed a verified release crediting `credits` artists.
    const verified = { status: 'ok', entity: 'release', title: 'Harbour Lights', year: 1998, release_group_mbid: GROUP,
      release_mbid: GROUP, tracklist: { local_count: 8, remote_count: 8, agrees: true },
      artist_line: { case: 'belongs', previous: null },
      credits: Array.from({ length: credits }, (_value, index) => ({
        name: `Band ${index}`, artist_mbid: BAND, artist_name: `Band ${index}`, join_phrase: ' & ' })) };
    context.buildMusicBrainzInfoVerifiedHtml(verified);
    input.value = RELEASE;
    return counter.measure(() => handlers.input.forEach((handler) => handler({ target: input })));
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/musicbrainz-album-info.js#wireMusicBrainzAlbumInfo',
    small: 1,
    large: 50,
    run: keystroke,
    budgets: { domMutations: 2, domQueries: 0, timers: 1, requests: 0, outputEmissions: 1, markupBytes: 4000 },
    growth: { metric: 'markupBytes', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

test('what album research found about the album and its artist shows with its sources', () => {
  const { context } = loadContext();
  const research = { asked_state: null, verdict: 'same', reason: 'Listed there.', sources: [{ url: 'https://example.org/a', site: 'example.org' }],
    replacements: [], provider: 'openai', model: 'm' };

  const html = context.buildMusicBrainzAlbumInfoHtml(info({ research, artist_research: { ...research, reason: 'A band of that name.' } }));

  assert.match(text(html), /Album research Found on the web\. Listed there\. Sources: example\.org Answered by OpenAI \(m\) Artist research/);
  assert.doesNotMatch(text(context.buildMusicBrainzAlbumInfoHtml(info())), /research/i);
});

const PAGE_PATH = '/api/musicbrainz/albums/identity/web-page';
const INFO_PATH = '/api/musicbrainz/albums/identity';
const SHOP = 'https://shop.example/lights';
const shopPage = (extra = {}) => ({ source: 'web', reference: SHOP, url: SHOP, site: 'shop.example', title: 'Harbour Lights at the shop', how: 'added by you',
  removable: true, tag_source: false, has_tracks: true, ...extra });

// The open form, wired as the dialog does it. ``after``: what the album reads as once something was changed.
async function openForm(extra = {}, { after = extra, saved = [{ status: 'saved' }], link = null } = {}) {
  const loaded = loadContext({ responses: { [`GET ${PAGE_PATH}?album_key=k1`]: { status: 200, body: link } } });
  const { context, requests, dialogs } = loaded;
  const respond = context.fetch;
  let reads = 0;
  context.fetch = async (url, options = {}) => {
    const answer = await respond(url, options);
    if (url === `${INFO_PATH}?album_key=k1`) { reads += 1; return { ...answer, json: async () => info(reads === 1 ? extra : after) }; }
    return options.method === 'PUT' ? { ...answer, json: async () => (saved.length > 1 ? saved.shift() : saved[0]) } : answer;
  };
  await context.openMusicBrainzAlbumInfo('k1');
  const handlers = { input: [], click: [], change: [] };
  const node = () => { const made = { innerHTML: '', textContent: '', error: false, classList: { toggle: (_name, on) => { made.error = on; } } }; return made; };
  const release = { value: '' };
  const nodes = formNodes(node, release);
  const form = { closed: false, enabled: false };
  const content = { querySelector: (selector) => nodes[selector], contains: () => !form.closed,
    addEventListener: (name, handler) => { handlers[name].push(handler); } };
  context.setTimeout = (run) => { run(); return 1; };
  dialogs[0].onMount(content, { setSubmitEnabled: (value) => { form.enabled = value; } });
  const settled = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise((resolve) => { setImmediate(resolve); }); };
  const fire = async (name, event) => { handlers[name].forEach((handler) => handler({ preventDefault() {}, ...event })); await settled(); };
  const list = nodes['[data-album-remote-resources]'];
  const { input: field, '[data-detail-link-connect]': connect, '[data-detail-link-helper]': pageHelper } = nodes.parts['web-page'];
  return Object.assign(form, { ...loaded, release, field, connect, list, parts: nodes.parts, discogs: nodes['[data-musicbrainz-info-discogs]'],
    html: dialogs[0].contentHtml, submit: () => dialogs[0].onSubmit(content),
    helper: () => nodes.parts['musicbrainz-album']['[data-detail-link-helper]'], pageHelper: () => pageHelper,
    typeRelease: (value) => { release.value = value; return fire('input', { target: release }); },
    typePage: (value, kind = 'web-page') => { nodes.parts[kind].input.value = value; return fire('input', { target: nodes.parts[kind].input }); },
    connectPage: (kind = 'web-page') => fire('click', { target: { closest: (selector) => (selector === '[data-detail-link-connect]' ? nodes.parts[kind][selector] : null) } }),
    press: (name, index) => fire('click', { target: { closest: (selector) => (selector === `[data-${name}]`
      ? { dataset: { [name.replace(/-(\w)/g, (_match, letter) => letter.toUpperCase())]: String(index) } } : null) } }) });
}

test('the MusicBrainz field takes MusicBrainz alone: another site is refused at once and nobody is asked', async () => {
  const form = await openForm();
  for (const [url, said] of [['https://www.discogs.com/release/4411', 'This is a Discogs link. Paste it in the Discogs field.'],
    [SHOP, 'This is not a MusicBrainz link. Paste it in the web page field.']]) {
    await form.typeRelease(url);
    assert.equal(form.helper().textContent, said);
    assert.deepEqual([form.helper().error, form.enabled], [true, false]);
  }
  assert.equal(form.requests.length, 1, 'only what the form opened with');
  assert.match(form.html, /for="musicbrainz-info-reference">MusicBrainz release group or release</);
});

test('a pasted page is connected by its own button, and the list shows it without the form being saved', async () => {
  const form = await openForm({}, { after: { resources: [shopPage()] } });
  assert.match(text(form.html), /Remote resources No connected resources yet\. Another web page Connect/);
  assert.equal(form.html.match(/<button[^>]*(disabled[^>]*data-detail-link-connect|data-detail-link-connect[^>]*disabled)/g).length, 2, 'Discogs and the web page');
  for (const [value, off] of [['lights', true], [SHOP, false], ['', true], [SHOP, false]]) {
    await form.typePage(value);
    assert.equal(form.connect.disabled, off, value);
  }
  await form.connectPage();
  assert.deepEqual(form.requests.slice(1), [['PUT', PAGE_PATH, { album_key: 'k1', url: SHOP }], ['GET', `${INFO_PATH}?album_key=k1`, undefined]]);
  assert.match(text(form.list.innerHTML), /Remote resources .*Harbour Lights at the shop shop\.example Added by you/);
  assert.deepEqual([form.field.value, form.field.disabled, form.connect.disabled, form.enabled], ['', false, true, false]);
  await form.typePage(SHOP);
  assert.equal(form.connect.disabled, true, 'a page that is connected already');
});

test('a link of another service is refused in the field it was pasted in, which names the right one', async () => {
  const form = await openForm();
  for (const [kind, url, said] of [
    ['web-page', `https://musicbrainz.org/release/${RELEASE}`, 'This is a MusicBrainz link. Paste it in the MusicBrainz field.'],
    ['web-page', 'https://www.discogs.com/release/4411', 'This is a Discogs link. Paste it in the Discogs field.'],
    ['discogs-release', SHOP, 'This is not a Discogs link. Paste it in the web page field.'],
    ['discogs-release', 'https://www.discogs.com/master/5-Lights', 'Paste the address of one release on Discogs.']]) {
    await form.typePage(url, kind);
    const { '[data-detail-link-helper]': helper, '[data-detail-link-connect]': connect } = form.parts[kind];
    assert.deepEqual([helper.textContent, helper.error, connect.disabled], [said, true, true], url);
    await form.connectPage(kind);
  }
  assert.equal(form.requests.length, 1, 'only what the form opened with');
});

const GIVEN = { id: 4411, title: 'Harbour Lights (Reissue)', year: '2004', labels: [{ name: 'Pier Records', catno: 'PR 9' }], formats: ['CD'], country: 'Sweden', matches_on: [] };
const DISCOGS_URL = 'https://www.discogs.com/release/4411';

test('a connected Discogs release is shown in the Discogs section at once, and the typed MusicBrainz release stays', async () => {
  const form = await openForm({ discogs_release: { id: 9, title: 'Found by a job' } }, { after: { discogs_release: { id: 9, title: 'Found by a job' }, discogs_given: GIVEN,
    resources: [shopPage({ url: DISCOGS_URL, reference: DISCOGS_URL, site: 'Discogs', title: GIVEN.title })] } });
  assert.match(text(form.html), /Found by a job/);
  form.release.value = RELEASE;
  await form.typePage('https://www.discogs.com/release/4411-Harbour-Lights?x=1', 'discogs-release');
  assert.match(form.parts['discogs-release']['[data-detail-link-open]'].innerHTML, new RegExp(`href="${DISCOGS_URL}"`));
  await form.connectPage('discogs-release');
  assert.deepEqual(form.requests.slice(1), [['PUT', PAGE_PATH, { album_key: 'k1', url: DISCOGS_URL }], ['GET', `${INFO_PATH}?album_key=k1`, undefined]]);
  assert.match(text(form.discogs.innerHTML), /^Release Harbour Lights \(Reissue\) 2004 Label Pier Records PR 9 Format CD Country Sweden$/);
  assert.match(text(form.list.innerHTML), /Harbour Lights \(Reissue\) Discogs Added by you/);
  assert.deepEqual([form.parts['discogs-release'].input.value, form.parts['discogs-release']['[data-detail-link-open]'].innerHTML, form.release.value], ['', '', RELEASE]);
});

test('a Discogs release that does not exist is refused with its reason, and nothing asks to keep it', async () => {
  const form = await openForm();
  form.context.fetch = async () => ({ ok: false, status: 422, json: async () => ({ detail: 'Discogs has no such release.' }) });
  await form.typePage(DISCOGS_URL, 'discogs-release');
  await form.connectPage('discogs-release');
  const { input, '[data-detail-link-helper]': helper } = form.parts['discogs-release'];
  assert.deepEqual([helper.textContent, helper.error, input.value, form.context.confirms.length], ['Discogs has no such release.', true, DISCOGS_URL, 0]);
});

test('a connected resource is one line: its page has one button, and taking it off is asked first', async () => {
  const discogs = { source: 'discogs', reference: '4411', url: 'https://www.discogs.com/release/4411', site: 'Discogs', icon: '/static/images/icons/discogs.svg',
    title: 'Harbour Lights', how: 'found by the app', removable: false, tag_source: true, tag_source_by: 'app' };
  const found = shopPage({ how: 'found by Claude, not read', removable: false });
  const form = await openForm({ resources: [discogs, found], web_page: { url: SHOP, site: 'shop.example', match_note: 'The page lists 1 more track.' } }, { after: { resources: [discogs] } });
  assert.match(text(form.html), /Harbour Lights Discogs Found by the app .*Harbour Lights at the shop shop\.example · not read · The page lists 1 more track\. Found by Claude/);
  assert.doesNotMatch(form.html, /href="https:\/\/(www\.discogs\.com\/release\/4411|shop\.example)/, 'the button alone leads to the page');
  assert.deepEqual(form.html.match(/data-album-resource-(open|remove|use)="\d"/g),
    ['data-album-resource-open="0"', 'data-album-resource-open="1"', 'data-album-resource-remove="1"'], 'the page the album was settled by can go too');
  assert.match(form.html, /aria-label="Tags come from this resource"/);
  await form.press('album-resource-open', 1);
  assert.deepEqual(form.context.opened.slice(0, 2), [SHOP, '_blank']);

  form.context.confirmAnswer = false;
  await form.press('album-resource-remove', 1);
  assert.equal(form.requests.length, 1, 'nothing is changed without the answer');
  assert.equal(form.context.confirms[0].message, 'Harbour Lights at the shop (shop.example) is taken off this album. It will not be proposed again.');
  form.context.confirmAnswer = true;
  await form.press('album-resource-remove', 1);
  assert.deepEqual(form.requests[1], ['PUT', PAGE_PATH, { album_key: 'k1', refuse: SHOP }]);
  assert.doesNotMatch(text(form.list.innerHTML), /at the shop/);
});

const FIT = { title: 'Lights', artist: 'Harbourline', files: 4, listed: 4, same: 1, by_title: 0, apart: [], apart_count: 0, has_lengths: true, from_search: false };

test('a page the app finds no list on is read by Claude while the form stays open', async () => {
  const form = await openForm({}, { after: { resources: [shopPage()] }, saved: [{ status: 'asking' }], link: { state: null, connected: { url: SHOP } } });
  await form.typePage(SHOP);
  await form.connectPage();
  assert.deepEqual(form.requests.slice(1).map(([method, url]) => `${method} ${url}`),
    [`PUT ${PAGE_PATH}`, `GET ${PAGE_PATH}?album_key=k1`, `GET ${INFO_PATH}?album_key=k1`]);
  assert.match(text(form.list.innerHTML), /Harbour Lights at the shop/);

  const closed = await openForm({}, { saved: [{ status: 'asking' }] });
  await closed.typePage(SHOP);
  closed.closed = true;
  await closed.connectPage();
  assert.equal(closed.requests.length, 2, 'nobody asks on for a closed form');
});

test('a page that does not fit, or cannot be read, is connected only once that is confirmed', async () => {
  const few = await openForm({}, { saved: [{ status: 'few_fit', fit: FIT }, { status: 'saved' }] });
  await few.typePage(SHOP);
  await few.connectPage();
  assert.equal(few.context.confirms[0].title, 'Connect anyway?');
  assert.match(few.context.confirms[0].message, /^Fewer than half of this album's songs are on this page: 1 of 4 songs with your length\./);
  assert.deepEqual(few.requests.filter(([method]) => method === 'PUT').map((request) => request[2]),
    [{ album_key: 'k1', url: SHOP }, { album_key: 'k1', url: SHOP, confirmed: true }]);

  const failed = await openForm({}, { saved: [{ status: 'failed', message: 'AI is off.' }] });
  failed.context.confirmAnswer = false;
  await failed.typePage(SHOP);
  await failed.connectPage();
  assert.deepEqual([failed.context.confirms[0].title, failed.context.confirms[0].message], ['Keep it as a link?', 'AI is off.']);
  assert.equal(failed.requests.length, 2);
  assert.equal(failed.field.value, SHOP, 'the address stays to be corrected');
});

test('a refused page says why, and the typed release is kept while the list is read anew', async () => {
  const form = await openForm({}, { after: { revision: 'r2', resources: [shopPage()] } });
  const answer = form.context.fetch;
  form.context.fetch = async () => ({ ok: false, status: 422, json: async () => ({ detail: 'That is not the address of a web page.' }) });
  await form.typePage(SHOP);
  await form.connectPage();
  assert.deepEqual([form.pageHelper().textContent, form.pageHelper().error, form.connect.disabled], ['That is not the address of a web page.', true, false]);

  form.context.fetch = answer;
  form.release.value = RELEASE;
  await form.connectPage();
  assert.equal(form.release.value, RELEASE);
  await form.submit();
  assert.deepEqual(form.requests.at(-1), ['PUT', INFO_PATH, { album_key: 'k1', revision: 'r2', reference: RELEASE }], 'saved with the album as it is now');
});

test('bounded: a keystroke in "Connect another page" costs the same for one connected resource or many', async () => {
  const { measureScalePair, createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const keystroke = async (count) => {
    const form = await openForm({ resources: Array.from({ length: count }, (_value, index) => shopPage({ url: `${SHOP}/${index}` })) });
    const counter = createInteractionCounter();
    return counter.measure(async () => {
      const before = [form.requests.length, form.list.innerHTML];
      await form.typePage(SHOP);
      counter.count('requests', form.requests.length - before[0]);
      counter.count('domMutations', Number(form.list.innerHTML !== before[1]));
      counter.count('outputEmissions', Number(form.connect.disabled === false));
    });
  };
  const { small, large } = await measureScalePair({ id: 'js:runtime/album-page-link.js#wireAlbumRemoteResources', small: 1, large: 22, run: keystroke,
    budgets: { requests: 0, domMutations: 0, outputEmissions: 1 }, growth: { metric: 'outputEmissions', largeMinusSmallMax: 0 } });
  assert.deepEqual(large, small);
});

test('genres found on the web are shown with their page and how the page tells them', () => {
  const genre = (subject_kind, value, basis) => ({ subject_kind, field: 'genre', value, basis, confidence: 'low', url: 'https://reviews.example/lights',
    site: 'reviews.example', read_at: '2026-12-20T10:00:00Z' });
  const { context } = loadContext();
  const shown = text(context.buildMusicBrainzAlbumInfoHtml(info({ web_genres: [genre('release', 'folk rock', 'stated'), genre('artist', 'art rock', 'judged')] })));
  assert.match(shown, /Also found on the web.*Genre: folk rock \( ?reviews\.example ?, read 2026-12-20, named there\)/);
  assert.match(shown, /Artist's genre: art rock \( ?reviews\.example ?, read 2026-12-20, concluded from the page\)/);
});

test('each field stands under its service\'s badge, and the badge at its end opens the page it names', () => {
  const { context } = loadContext();
  const html = context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY, release: RELEASE_ROW }));
  const names = [...html.matchAll(/utility-detail-link-field__name"><span class="ui-external-link--(\w+)" aria-hidden="true">.*?<label[^>]*>(.*?)<\/label>/g)];
  assert.deepEqual(names.map(([, service, name]) => [service, name]),
    [['musicbrainz', 'MusicBrainz release group or release'], ['discogs', 'Discogs release'], ['website', 'Another web page']]);
  assert.match(html, /data-detail-link-open><a class="ui-external-link ui-external-link--musicbrainz ui-external-link--icon-only"/);
  assert.match(context.detailLinkFieldOpenHtml('web-page', SHOP), /^<a class="ui-external-link ui-external-link--website[^>]*href="https:\/\/shop\.example\/lights".*<svg/);
});
