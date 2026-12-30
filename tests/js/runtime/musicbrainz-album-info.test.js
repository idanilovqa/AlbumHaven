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
  assert.match(text(html), /^MusicBrainz MusicBrainz release group or release URL or MBID/);
  assert.match(html, new RegExp(`value="${RELEASE}"`));
  assert.match(text(html), /Release: Harbour Lights \(1998\)/);
  assert.match(html, new RegExp(`href="https://musicbrainz.org/release/${RELEASE}"`));
  assert.match(text(html), /This album belongs to Harbourline \(Swedish trio\)/);
  assert.match(html, new RegExp(`href="https://musicbrainz.org/artist/${BAND}"`));
  assert.doesNotMatch(html, /on-page-alert/);
});

test('an album with a release and no artist of its own names every artist the release credits', () => {
  const { context } = loadContext();
  const credits = [{ name: 'Tidewater', artist_mbid: BAND, artist_name: 'Tidewater Signal', join_phrase: ' & ' },
    { name: 'Ada North', artist_mbid: PREVIOUS, artist_name: 'Ada North', join_phrase: '' }];
  const html = context.buildMusicBrainzAlbumInfoHtml(info({ release: RELEASE_ROW, credits }));
  assert.match(text(html), /This album belongs to Tidewater Signal &amp; Ada North/);
  assert.doesNotMatch(text(html), /No MusicBrainz artist match was found/);
  assert.match(html, new RegExp(`href="https://musicbrainz.org/artist/${BAND}"`));
  assert.match(html, new RegExp(`href="https://musicbrainz.org/artist/${PREVIOUS}"`));
  // The album's own artist comes first; a release crediting nobody known leaves the plain line.
  const own = text(context.buildMusicBrainzAlbumInfoHtml(info({ release: RELEASE_ROW, identity: IDENTITY, credits })));
  assert.match(own, /This album belongs to Harbourline \(Swedish trio\)/);
  assert.doesNotMatch(own, /Tidewater Signal/);
  assert.match(text(context.buildMusicBrainzAlbumInfoHtml(info({ release: RELEASE_ROW, credits: [] }))),
    /No MusicBrainz artist match was found/);
});

test('S2: an unmatched album says so in the compact info note and keeps its band line', () => {
  const html = loadContext().context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY }));
  assert.match(text(html), /^Add MusicBrainz release/);
  assert.match(html, /on-page-alert on-page-alert--info on-page-alert--compact/);
  assert.match(text(html), /No release group matched this album/);
  assert.match(text(html), /This album belongs to Harbourline \(Swedish trio\)/);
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

const openedPage = (html) => html.match(/data-musicbrainz-info-action>.*?data-open-musicbrainz-url="([^"]*)"/s)[1];

test('the field\'s link opens the page of what its ID is, and a bare ID of unknown kind opens none', () => {
  const { context } = loadContext();
  const shown = (release, value) => context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY, release }), value);
  assert.equal(openedPage(shown(RELEASE_ROW)), `https://musicbrainz.org/release/${RELEASE}`);
  assert.equal(openedPage(shown({ ...RELEASE_ROW, state: 'release_group', release_mbid: null })),
    `https://musicbrainz.org/release-group/${GROUP}`);
  // A typed ID the app has not verified: no page is guessed, the action is disabled.
  const typed = shown(RELEASE_ROW, PREVIOUS);
  assert.equal(openedPage(typed), '');
  assert.match(typed.match(/data-musicbrainz-info-action>.*?<\/span>/s)[0], /disabled/);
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
  const nodes = { '[data-musicbrainz-info-reference]': input, '[data-musicbrainz-info-helper]': node(),
    '[data-musicbrainz-info-result]': node(), '[data-musicbrainz-info-action]': node() };
  const timers = [];
  context.setTimeout = (run) => timers.push(run);
  context.clearTimeout = () => {};
  context.wireMusicBrainzAlbumInfo({ querySelector: (selector) => nodes[selector],
    addEventListener: (name, handler) => { handlers[name] = handler; } },
  { setSubmitEnabled: () => {} }, info({ identity: IDENTITY, release: RELEASE_ROW }), 'k1');
  const link = () => nodes['[data-musicbrainz-info-action]'].innerHTML.match(/data-open-musicbrainz-url="([^"]*)"/)[1];
  const type = (value) => { input.value = value; handlers.input({ target: input }); };
  type(PREVIOUS);
  assert.equal(link(), '', 'not verified yet: no page');
  timers.pop()();
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.equal(link(), `https://musicbrainz.org/release/${PREVIOUS}`, 'verified as a release');
  type(RELEASE);
  assert.equal(link(), `https://musicbrainz.org/release/${RELEASE}`, 'the stored release again');
});

test('S7: a stored Discogs release is shown read-only in its own section', () => {
  const html = loadContext().context.buildMusicBrainzAlbumInfoHtml(info({
    identity: IDENTITY, discogs_release: { id: 4242, title: 'Harbour Lights', year: 1998 } }));
  assert.match(text(html), /Discogs Release: Harbour Lights \(1998\)/);
  assert.match(html, /href="https:\/\/www.discogs.com\/release\/4242"/);
  assert.doesNotMatch(html, /Discogs release URL or ID/, 'adding a Discogs release is not in this slice');
});

test('a verified reference names what saving changes for this album', () => {
  const { context } = loadContext();
  const credits = [{ name: 'Harbourline', artist_mbid: BAND, artist_name: 'Harbourline', join_phrase: '' }];
  const line = (artistLine) => text(context.buildMusicBrainzInfoVerifiedHtml({
    status: 'ok', entity: 'release', title: 'Harbour Lights', year: 1998, credits, release_group_mbid: GROUP,
    release_mbid: RELEASE, tracklist: { local_count: 8, remote_count: 8, agrees: true }, artist_line: artistLine }));
  assert.match(line({ case: 'will_belong', previous: null }), /This album will now belong to Harbourline$/);
  assert.match(line({ case: 'belongs', previous: null }), /This album belongs to Harbourline$/);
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
    const nodes = { '[data-musicbrainz-info-reference]': input, '[data-musicbrainz-info-helper]': node(),
      '[data-musicbrainz-info-result]': node(), '[data-musicbrainz-info-action]': node() };
    const content = {
      querySelector: (selector) => { counter.count('domQueries'); return nodes[selector]; },
      addEventListener: (name, handler) => { counter.count('listeners'); handlers[name] = handler; },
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
    return counter.measure(() => handlers.input({ target: input }));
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

// Types `value` into the open form and waits for its check; `submit` saves it.
async function typeReference(extra, value, page, saved = { status: 'saved' }, link = null) {
  const { context, requests, dialogs } = loadContext({ responses: {
    'GET /api/musicbrainz/albums/identity?album_key=k1': { status: 200, body: info(extra) },
    [`POST ${PAGE_PATH}/verify`]: { status: 200, body: page }, [`PUT ${PAGE_PATH}`]: { status: 200, body: saved },
    [`GET ${PAGE_PATH}?album_key=k1`]: { status: 200, body: link } } });
  await context.openMusicBrainzAlbumInfo('k1');
  const handlers = {};
  const node = () => ({ innerHTML: '', textContent: '', classList: { toggle: () => {} } });
  const input = { value: '' };
  const nodes = { '[data-musicbrainz-info-reference]': input, '[data-musicbrainz-info-helper]': node(),
    '[data-musicbrainz-info-result]': node(), '[data-musicbrainz-info-action]': node() };
  let enabled = false;
  const delays = [];
  context.setTimeout = (run, delay) => { delays.push(delay); run(); return 1; };
  dialogs[0].onMount({ querySelector: (selector) => nodes[selector], addEventListener: (name, handler) => { handlers[name] = handler; } },
    { setSubmitEnabled: (value) => { enabled = value; } });
  input.value = value;
  handlers.input({ target: input });
  await new Promise((resolve) => { setImmediate(resolve); });
  return { requests, dialogs, delays, shown: text(nodes['[data-musicbrainz-info-result]'].innerHTML),
    helper: nodes['[data-musicbrainz-info-helper]'].textContent, helperNow: () => nodes['[data-musicbrainz-info-helper]'].textContent,
    press: (attribute) => handlers.click({ target: { closest: (selector) => (selector === `[${attribute}]` ? {} : null) }, preventDefault() {} }),
    enabled: () => enabled, submit: () => dialogs[0].onSubmit({ querySelector: (selector) => nodes[selector] }) };
}

test('a pasted web page is checked by the app, says what differs, and is saved as the owner\'s own choice', async () => {
  const url = 'https://shop.example/lights';
  const form = await typeReference({}, url, { status: 'ok', url, site: 'shop.example', proves_album: false,
    problem: 'It lists 9 tracks; there are 8 files.', outcome: 'fits' });
  assert.match(form.shown, /Web page: shop\.example .*Most of this album's songs are on it\. It lists 9 tracks; there are 8 files\./);
  assert.equal(form.helper, '');
  assert.equal(form.enabled(), true);
  assert.deepEqual(form.delays, [1500], 'the server opens a page once the address is written, not at each pause in typing it');
  assert.equal(await form.submit(), 'saved');
  assert.deepEqual(form.requests.slice(1), [['POST', `${PAGE_PATH}/verify`, { album_key: 'k1', url }],
    ['PUT', PAGE_PATH, { album_key: 'k1', url }]]);
});

test('a chosen web page is shown when the form opens, and an empty field removes it', async () => {
  const web_page = { url: 'https://shop.example/lights', site: 'shop.example', proves_album: true };
  const form = await typeReference({ web_page }, '', {});
  assert.match(form.dialogs[0].contentHtml, /value="https:\/\/shop\.example\/lights"/);
  assert.doesNotMatch(text(form.dialogs[0].contentHtml), /No release group matched/);
  assert.match(form.helper, /removes this web page from the album\. It will not be proposed again/);
  assert.equal(form.enabled(), true);
  await form.submit();
  assert.deepEqual(form.requests.at(-1), ['PUT', PAGE_PATH, { album_key: 'k1', refuse: web_page.url }]);
});

test('a page beside a release has its own button, and removing it leaves the release alone', async () => {
  const web_page = { url: 'https://shop.example/lights', site: 'shop.example', proves_album: true, match_note: 'The page lists 1 more track.' };
  const form = await typeReference({ web_page, ...RELEASE_ROW }, RELEASE, {});
  assert.match(text(form.dialogs[0].contentHtml), /This is the album, with a difference: The page lists 1 more track\..*Remove web page/);
  assert.equal(form.enabled(), false);
  form.press('data-musicbrainz-info-remove-page');
  assert.match(form.helperNow(), /removes this web page/);
  assert.equal(form.enabled(), true);
  await form.submit();
  assert.deepEqual(form.requests.at(-1), ['PUT', PAGE_PATH, { album_key: 'k1', refuse: web_page.url }]);
});

test('a page that could not be read is not blamed on MusicBrainz', async () => {
  const form = await typeReference({}, 'https://shop.example/lights', { status: 'unavailable' });
  assert.equal(form.helper, 'The page could not be checked. Try again shortly.');
});

const FIT = { title: 'Lights', artist: 'Harbourline', files: 4, listed: 4, same: 1, by_title: 0, apart: [], apart_count: 0, has_lengths: true, from_search: false };

test('a page the app finds no list on is read by Claude while the form stays open', async () => {
  const url = 'https://shop.example/lights';
  const unread = { status: 'ok', url, site: 'shop.example', proves_album: false, problem: 'The app found no track list with lengths on this page.', outcome: 'unread' };
  const done = await typeReference({}, url, unread, { status: 'asking' }, { state: null, connected: { url, site: 'shop.example' } });
  assert.match(done.shown, /found no track list with lengths on this page\. On Save, Claude reads it\./);
  assert.equal(await done.submit(), 'saved');
  assert.deepEqual(done.requests.slice(-2), [['PUT', PAGE_PATH, { album_key: 'k1', url }], ['GET', `${PAGE_PATH}?album_key=k1`, undefined]]);
  assert.equal(done.helperNow(), 'Claude is reading this page…');
});

test('a page that does not connect says why, and only a second save keeps it', async () => {
  const url = 'https://shop.example/lights';
  const few = await typeReference({}, url, { status: 'ok', url, site: 'shop.example', problem: 'x', outcome: 'few_fit', fit: FIT }, { status: 'few_fit', fit: FIT });
  assert.match(few.shown, /Fewer than half of this album's songs are on this page: 1 of 4 songs with your length\./);
  await assert.rejects(few.submit(), /1 of 4 songs with your length\. Save again to connect it anyway\./);
  await few.submit().catch(() => {});
  assert.deepEqual(few.requests.slice(-2).map((request) => request[2]), [{ album_key: 'k1', url }, { album_key: 'k1', url, confirmed: true }]);

  const failed = await typeReference({}, url, { status: 'ok', url, site: 'shop.example', problem: 'x', outcome: 'unread' }, { status: 'failed', message: 'AI is off.' });
  await assert.rejects(failed.submit(), /^Error: AI is off\. Save again to keep it as a link\.$/);
});

test('the form lists every connected resource as the Problematic Files panel does, without its actions', async () => {
  const web_page = { url: 'https://shop.example/lights', site: 'shop.example', proves_album: true };
  const resources = [
    { source: 'discogs', reference: '4411', url: 'https://www.discogs.com/release/4411', site: 'discogs.com', title: 'Harbour Lights',
      how: 'found by the app', removable: false, tag_source: true, tag_source_by: 'app', has_tracks: true },
    { source: 'web', reference: web_page.url, url: web_page.url, site: 'shop.example', title: 'Harbour Lights at the shop',
      how: 'chosen by you', removable: true, tag_source: false, has_tracks: true }];
  const form = await typeReference({ web_page, resources, discogs_release: { id: 4411, title: 'Harbour Lights', year: 2011 } }, '', {});
  const html = form.dialogs[0].contentHtml;
  assert.match(text(html), /Connected Resources.*Harbour Lights.*found by the app.*Harbour Lights at the shop.*chosen by you/);
  assert.match(html, /aria-label="Tags come from this resource"/);
  assert.doesNotMatch(html, /data-album-resource-(use|remove)/, 'what the form changes is its own field and button');
  assert.doesNotMatch(text(html), /Web page:/, 'the page is named once, in the list');
  assert.equal((text(html).match(/Discogs/g) || []).length <= 1, true, 'and Discogs has no second section');
  assert.match(html, /data-musicbrainz-info-remove-page/);
});

test('genres found on the web are shown with their page and how the page tells them', async () => {
  const genre = (subject_kind, value, basis) => ({ subject_kind, field: 'genre', value, basis, confidence: 'low', url: 'https://reviews.example/lights',
    site: 'reviews.example', read_at: '2026-12-20T10:00:00Z' });
  const form = await typeReference({ web_genres: [genre('release', 'folk rock', 'stated'), genre('artist', 'art rock', 'judged')] }, '', {});
  const shown = text(form.dialogs[0].contentHtml);
  assert.match(shown, /Also found on the web.*Genre: folk rock \( ?reviews\.example ?, read 2026-12-20, named there\)/);
  assert.match(shown, /Artist's genre: art rock \( ?reviews\.example ?, read 2026-12-20, concluded from the page\)/);
});

test('the field\'s open action shows the MusicBrainz badge, dimmed in place while the field names no page', () => {
  const { context } = loadContext();
  const action = (html) => html.match(/data-musicbrainz-info-action>(.*?<\/button>)/s)[1];
  const open = action(context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY, release: RELEASE_ROW })));
  const off = action(context.buildMusicBrainzAlbumInfoHtml(info({ identity: IDENTITY, release: RELEASE_ROW }), PREVIOUS));

  for (const html of [open, off]) {
    assert.match(html, /class="[^"]*search-field-button ui-external-link--musicbrainz[^"]*"/);
    assert.match(html, /<span class="action-button__icon ui-external-link__icon" aria-hidden="true"><\/span>/);
    assert.doesNotMatch(html, /ui-icon--external|<svg/);
  }
  assert.match(open, /title="Open release page"/);
  assert.doesNotMatch(open, / disabled/);
  assert.match(off, / disabled/);
});
