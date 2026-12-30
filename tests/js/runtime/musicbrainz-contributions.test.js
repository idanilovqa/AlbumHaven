const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// The prepared form, the review and the list. Nothing here opens or posts to MusicBrainz: the submitted form and the
// opened addresses are only recorded.
const root = path.join(__dirname, '../../..');
const js = path.join(root, 'music_app/static/js');
// The draft the server's own test builds (tests/py/test_musicbrainz_contributions.py).
const RELEASE_DRAFT = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/musicbrainz_contributions/release_draft.json'), 'utf8'));
const MANAGE = 'library.musicbrainz_contributions.manage';
const ARTIST = '11111111-1111-4111-8111-111111111111';
const row = (id, overrides = {}) => ({ id, kind: 'add_release', title: `Tide ${id}`, artist: 'Lantern Choir', state: 'new', state_at: null, view: 'open', ...overrides });
const plain = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let turn = 0; turn < 8; turn += 1) await new Promise((resolve) => setImmediate(resolve)); };
const text = (html) => html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

function loadContext(responses = {}, { allowed = true, location } = {}) {
  const log = { requests: [], dialogs: [], toasts: [], forms: [], opened: [], copied: [] };
  const element = (tag) => ({ tag, children: [], append(child) { this.children.push(child); }, remove() { this.removed = true; },
    submit() { log.forms.push({ ...this, inputs: this.children.map(({ name, value }) => [name, value]) }); } });
  const els = { overlay: {}, sidebarLabel: {}, list: { innerHTML: '' }, detail: { innerHTML: '', querySelector: () => null, contains: () => false } };
  const context = vm.createContext({
    console, module: { exports: {} }, URLSearchParams, log, els, activeAppFormDialog: null,
    ...(location ? { location, crypto: require('node:crypto').webcrypto } : {}),
    state: { utility: { activeTab: 'contributions' } },
    AlbumHavenCapabilities: { allows: (action) => allowed && action === MANAGE },
    NavigationTree: { renderItem: ({ label, count, selected, attributes }) => `<button data-contribution-kind="${attributes['data-contribution-kind']}"${selected ? ' aria-current="true"' : ''}>${label}${count === null ? '' : ` ${count}`}</button>` },
    document: { createElement: element, body: { append() {} }, getElementById: () => null },
    navigator: { clipboard: { writeText: async (value) => { log.copied.push(value); } } },
    open: (...args) => log.opened.push(args),
    escapeHtml: (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    buildUtilitySectionHeading: (title) => `<h4>${title}</h4>`,
    getUtilityModalElements: () => els,
    showToast: (message) => log.toasts.push(message),
    showAppFormDialog: (options) => new Promise((resolve) => { log.dialogs.push({ ...options, answer: resolve }); }),
    fetch: async (url, options = {}) => {
      const key = `${options.method || 'GET'} ${url}`;
      log.requests.push(options.body ? [key, JSON.parse(options.body)] : [key]);
      const answer = responses[key] ?? { status: 404, body: { detail: 'Gone.' } };
      const { status = 200, body } = typeof answer === 'function' ? await answer() : answer;
      return { ok: status < 400, status, json: async () => body };
    },
  });
  context.window = context;
  for (const file of ['button-component.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js', 'runtime/in-page-tabs.js', 'runtime/musicbrainz-contributions.js']) {
    vm.runInContext(fs.readFileSync(path.join(js, file), 'utf8'), context);
    if (file === 'button-component.js') context.ButtonComponent ||= context.module.exports;
  }
  return context;
}

// A click on a control carrying these attributes, alone in its page.
function click(attributes) {
  const node = { dataset: {}, isConnected: false, setAttribute() {}, removeAttribute() {}, getAttribute: (name) => attributes[name] ?? null,
    closest: (selector) => [...selector.matchAll(/\[([a-z-]+)\]/g)].every(([, name]) => name in attributes) && !selector.startsWith('.') ? node : null };
  Object.entries(attributes).forEach(([name, value]) => { node.dataset[name.slice(5).replace(/-([a-z])/g, (_all, letter) => letter.toUpperCase())] = String(value); });
  return { target: node, preventDefault() {}, stopPropagation() {} };
}

function mountDialog(dialog) {
  let listener;
  const enabled = [];
  dialog.onMount({ firstElementChild: { addEventListener: (_name, run) => { listener = run; } } }, { setSubmitEnabled: (value) => enabled.push(value) });
  return { press: (attributes) => listener(click(attributes)), enabled };
}

const chosenByDefault = (draft) => new Set(draft.fields.filter((field) => field.on).map((field) => field.key));

test('the whole Add release form is the documented one, with an edit note naming its sources', () => {
  const context = loadContext();
  const form = plain(context.composeContributionForm(RELEASE_DRAFT, chosenByDefault(RELEASE_DRAFT)));
  assert.equal(form.method, 'post');
  assert.equal(form.url, 'https://musicbrainz.org/release/add');
  assert.deepEqual(form.inputs, [
    ['name', 'Quiet Tide'],
    ['artist_credit.names.0.mbid', 'cccccccc-1111-4111-8111-111111111111'],
    ['artist_credit.names.0.name', 'Lantern Choir'],
    ['artist_credit.names.0.artist.name', 'Lantern Choir'],
    ['type', 'Album'],
    ['events.0.date.year', '1994'], ['events.0.date.month', '3'], ['events.0.country', 'GB'],
    ['labels.0.name', 'Harbour Records'], ['labels.0.catalog_number', 'HR 12'],
    ['barcode', '5012345678900'],
    ['mediums.0.track.0.name', 'Ebb'], ['mediums.0.track.0.number', 'A1'],
    ['mediums.0.track.1.name', 'Neap'], ['mediums.0.track.1.number', 'B1'],
    ['mediums.0.format', '12" Vinyl'],
    ['mediums.0.track.0.length', '200000'], ['mediums.0.track.1.length', '201000'],
    ['mediums.1.track.0.name', 'Slack'], ['mediums.1.track.0.number', 'C1'],
    ['mediums.1.format', '12" Vinyl'], ['mediums.1.track.0.length', '199000'],
    ['urls.0.url', 'https://www.discogs.com/release/4501'],
    ['edit_note', 'Sources:\nhttps://www.discogs.com/release/4501\nThe tags of my own copy'],
  ]);
});

test('lists are numbered without gaps, and a disc turned off takes its format and lengths with it', () => {
  const context = loadContext();
  const chosen = new Set(RELEASE_DRAFT.fields.map((field) => field.key));
  chosen.delete('disc-1-titles');
  chosen.delete('discogs-link');
  const names = plain(context.composeContributionForm(RELEASE_DRAFT, chosen).inputs).map(([name]) => name);
  assert.deepEqual(names.filter((name) => name.startsWith('mediums.')),
    ['mediums.0.track.0.name', 'mediums.0.track.0.number', 'mediums.0.format', 'mediums.0.track.0.length']);
  assert.deepEqual(names.filter((name) => name.startsWith('urls.')), ['urls.0.url']);
});

test('the review shows each value with its evidence, and what rests on one page is off', () => {
  const context = loadContext();
  const item = { ...row(1), chosen_fields: null, draft: RELEASE_DRAFT };
  const html = context.buildContributionReviewHtml(item, context.contributionChoice(item));
  const page = html.slice(html.lastIndexOf('contribution-review__field"'));
  assert.match(page, /aria-checked="false"/);
  assert.match(text(page), /https:\/\/shop\.example\/quiet-tide From shop\.example Only one web page says this\./);
  assert.match(text(html), /Title Quiet Tide From Discogs , Your files&#39; tags/);
  const kept = context.contributionChoice({ ...item, chosen_fields: ['title', 'gone', 'page-https://shop.example/quiet-tide'] });
  assert.deepEqual([...kept], ['title'], 'a saved review keeps what was left on, but what one page says starts off again');
});

test('confirming opens the filled form in the click, then follows with the user’s word', async () => {
  const item = { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT };
  const context = loadContext({
    'GET /api/contributions/4': { body: item },
    'PUT /api/contributions/4/state': { body: row(4, { state: 'opened' }) },
  });
  const { log } = context;
  void context.reviewContribution(4);
  await settle();
  const [review] = log.dialogs;
  assert.equal(review.submitEnabled, true);
  const { press, enabled } = mountDialog(review);
  press({ 'data-contribution-choice': 0 });
  press({ 'data-contribution-choice': 0 });
  assert.deepEqual(enabled, [false, true], 'a release needs its title');
  assert.equal(log.forms.length, 0, 'nothing opens before the user confirms');
  const answer = review.onSubmit();
  assert.equal(log.forms.length, 1, 'the form is submitted inside the click');
  const [form] = log.forms;
  assert.deepEqual([form.method, form.action, form.target, form.rel], ['post', 'https://musicbrainz.org/release/add', '_blank', 'noopener noreferrer']);
  assert.ok(!form.inputs.some(([name]) => name === 'redirect_uri' || name === 'make_votable'));
  review.answer(answer);
  await settle();
  assert.deepEqual(log.requests[1][1].state, 'opened');
  assert.ok(log.requests[1][1].fields.includes('title'));
  const follow = log.dialogs[1];
  assert.equal(follow.submitLabel, 'I submitted it');
  follow.answer(true);
  await settle();
  assert.deepEqual(log.requests[2], ['PUT /api/contributions/4/state', { state: 'submitted' }]);
});

test('a new release\'s form carries a keyed return address, which the review names and the server is told', async () => {
  const item = { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT };
  const context = loadContext({
    'GET /api/contributions/4': { body: item },
    'PUT /api/contributions/4/state': { body: row(4, { state: 'opened' }) },
  }, { location: { protocol: 'http:', origin: 'http://localhost:5000' } });
  const { log } = context;
  void context.reviewContribution(4);
  await settle();
  const [review] = log.dialogs;
  assert.match(text(review.contentHtml), /MusicBrainz is also given this app's address \(http:\/\/localhost:5000\)/);
  review.answer(review.onSubmit());
  await settle();
  const back = log.forms[0].inputs.filter(([name]) => name === 'redirect_uri');
  assert.equal(back.length, 1);
  const [, key] = back[0][1].match(/^http:\/\/localhost:5000\/api\/contributions\/4\/returned\/([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/);
  assert.equal(log.requests[1][1].return_key, key, 'the server keeps the key of this opening');
  mountDialog(log.dialogs[1]).press({ 'data-contribution-open': '1' });
  assert.equal(log.forms[1].inputs.find(([name]) => name === 'redirect_uri')[1], back[0][1], 'opening the page again keeps the address');
  log.dialogs[1].answer(false);
  await settle();
  assert.equal(log.requests.length, 2, 'no word, nothing more is saved');

  // No address to return to (a page not served over http): the form goes without one, and nothing is said of it.
  const packaged = loadContext({ 'GET /api/contributions/4': { body: item }, 'PUT /api/contributions/4/state': { body: row(4, { state: 'opened' }) } },
    { location: { protocol: 'tauri:', origin: 'tauri://localhost' } });
  void packaged.reviewContribution(4);
  await settle();
  assert.doesNotMatch(text(packaged.log.dialogs[0].contentHtml), /app's address/);
  packaged.log.dialogs[0].answer(packaged.log.dialogs[0].onSubmit());
  await settle();
  assert.ok(!packaged.log.forms[0].inputs.some(([name]) => name === 'redirect_uri'));
  assert.ok(!('return_key' in packaged.log.requests[1][1]));

  // An artist's form is a GET, and MusicBrainz documents no return for it.
  const artist = { ...row(5, { kind: 'add_artist' }), chosen_fields: null,
    draft: { mode: 'form', form: { method: 'get', url: 'https://musicbrainz.org/artist/create' }, notes: [], fields: [
      { key: 'name', label: 'Name', value: 'Lantern Choir', inputs: [['edit-artist.name', 'Lantern Choir']], on: true, required: true, sources: [] }] } };
  assert.equal(loadContext({}, { location: { protocol: 'http:', origin: 'http://localhost:5000' } }).contributionReturn(artist), null);
});

test('a submitted row says whether MusicBrainz made the release, and opens it', () => {
  const context = loadContext();
  const made = '22222222-2222-4222-8222-222222222222';
  const rows = [row(1, { view: 'submitted', state: 'submitted', returned_mbid: made }), row(2, { view: 'submitted', state: 'submitted', returned_mbid: null })];
  const html = context.buildContributionTableHtml('contributions', rows);
  assert.match(text(html), /Tide 1 Created on MusicBrainz .*Open release.*Tide 2 Waiting for MusicBrainz/);
  assert.equal(text(html).split('The album is matched to it here once this library\u2019s MusicBrainz source has the new release').length, 2);
  assert.equal(html.match(/data-contribution-release=/g).length, 1);
  assert.equal(context.handleContributionEvent(click({ 'data-contribution-release': '1' }), rows), true);
  assert.deepEqual(plain(context.log.opened), [[`https://musicbrainz.org/release/${made}`, '_blank', 'noopener,noreferrer']]);
});

test('a page without a way in is opened as it is, with every value ready to copy', async () => {
  const draft = { mode: 'copy', page: `https://musicbrainz.org/artist/${ARTIST}/add-alias`, notes: [], fields: [
    { key: 'alias-1', label: 'Alias', value: 'L. Quire', current: null, on: true, weak: null, problem: null, others: [], required: false, needs: null, item: null, inputs: [],
      sources: [{ kind: 'discogs', name: 'Discogs', url: 'https://www.discogs.com/artist/77' }] }] };
  const context = loadContext({ 'GET /api/contributions/5': { body: { ...row(5, { kind: 'aliases' }), chosen_fields: null, draft } },
    'PUT /api/contributions/5/state': { body: row(5, { kind: 'aliases', state: 'opened' }) } });
  const { log } = context;
  void context.reviewContribution(5);
  await settle();
  log.dialogs[0].answer(log.dialogs[0].onSubmit());
  assert.deepEqual(plain(log.opened), [[draft.page, '_blank', 'noopener,noreferrer']]);
  assert.equal(log.forms.length, 0);
  await settle();
  assert.match(text(log.dialogs[1].contentHtml), /Alias L\. Quire Edit note Sources: https:\/\/www\.discogs\.com\/artist\/77/);
  const { press } = mountDialog(log.dialogs[1]);
  press({ 'data-contribution-copy': 0 });
  await settle();
  assert.deepEqual(log.copied, ['L. Quire']);
});

test('a prepared form or page that leads anywhere else is not opened', () => {
  const context = loadContext();
  context.openContributionPage({ mode: 'copy', page: 'https://musicbrainz.org.example/x' }, new Set());
  context.openContributionPage({ ...RELEASE_DRAFT, form: { method: 'post', url: 'https://musicbrainz.org.example/x' } }, chosenByDefault(RELEASE_DRAFT));
  assert.equal(context.log.opened.length + context.log.forms.length, 0);
});

test('a Discogs gap is only a link: nothing is prepared, saved or asked', async () => {
  const context = loadContext({ 'GET /api/contributions/6': { body: { ...row(6, { kind: 'discogs_facts' }), chosen_fields: null,
    draft: { mode: 'link', page: 'https://www.discogs.com/release/4501', notes: [], fields: [] } } } });
  const { log } = context;
  void context.reviewContribution(6);
  await settle();
  assert.equal(log.dialogs[0].submitLabel, 'Open Discogs');
  assert.equal(log.dialogs[0].submitEnabled, true);
  log.dialogs[0].answer(log.dialogs[0].onSubmit());
  await settle();
  assert.deepEqual([log.opened.length, log.dialogs.length, log.requests.length], [1, 1, 1]);
});

test('the list reads one page at a time and names its kinds with their counts', async () => {
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(1), row(2, { state: 'opened' })], next: { title: 'tide 2', id: 2 }, counts: { add_release: 1001, aliases: 3 }, most_counted: 1000 } },
    'GET /api/contributions?view=open&after_title=tide+2&after_id=2': { body: { items: [row(3)], next: null, counts: null, most_counted: 1000 } },
    'GET /api/contributions?view=open&kind=aliases': { body: { items: [row(9, { kind: 'aliases' })], next: null, counts: { add_release: 1001, aliases: 3 }, most_counted: 1000 } },
  });
  const { els, log } = context;
  await context.loadUtilityContributions();
  assert.match(text(els.list.innerHTML), /Everything Missing album 1000\+ Aliases 3/);
  assert.match(text(els.detail.innerHTML), /Tide 2 Opened .*I submitted it/);
  assert.equal(context.handleContributionEvent(click({ 'data-contributions-more': '1' })), true);
  await settle();
  assert.match(text(els.detail.innerHTML), /Tide 1.*Tide 3/);
  assert.doesNotMatch(els.detail.innerHTML, /data-contributions-more/);
  context.handleContributionEvent(click({ 'data-contribution-kind': 'aliases' }));
  context.handleContributionEvent(click({ 'data-contribution-kind': 'aliases' }));
  await settle();
  assert.equal(log.requests.length, 3, 'the kind already shown is not read again');
  assert.doesNotMatch(text(els.detail.innerHTML), /Tide 1 /);
});

test('the list says how far its first fill is, and stops saying so once it is done', async () => {
  const page = (filling) => ({ body: { items: [row(1)], next: null, counts: { add_release: 1 }, filling, most_counted: 1000 } });
  const context = loadContext({ 'GET /api/contributions?view=open': page({ done: 1200, total: 13400 }),
    'GET /api/contributions?view=submitted': page(null) });
  await context.loadUtilityContributions();
  assert.match(text(context.els.detail.innerHTML), /Still listing what your library can contribute: 1,200 of 13,400 checked/);
  await context.chooseContributionList({ view: 'submitted' });
  assert.doesNotMatch(text(context.els.detail.innerHTML), /Still listing/);
});

test('dismissing takes the row out of its view without reading the list again', async () => {
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(1), row(2)], next: null, counts: { add_release: 2 }, most_counted: 1000 } },
    'PUT /api/contributions/1/state': { body: row(1, { state: 'dismissed', view: 'dismissed' }) },
  });
  await context.loadUtilityContributions();
  context.handleContributionEvent(click({ 'data-contribution-dismiss': '1' }));
  await settle();
  assert.deepEqual(context.log.requests.at(-1), ['PUT /api/contributions/1/state', { state: 'dismissed' }]);
  assert.doesNotMatch(text(context.els.detail.innerHTML), /Tide 1 /);
  assert.match(text(context.els.list.innerHTML), /Missing album 1$/);
});

test('a late answer never replaces the view chosen since, and a failure offers to try again', async () => {
  let release;
  const context = loadContext({
    'GET /api/contributions?view=open': () => new Promise((resolve) => { release = () => resolve({ body: { items: [row(1)], next: null, counts: {}, most_counted: 1000 } }); }),
    'GET /api/contributions?view=dismissed': { status: 503, body: { detail: 'Contributions are unavailable. Try again shortly.' } },
  });
  void context.loadUtilityContributions();
  await settle();
  void context.chooseContributionList({ view: 'dismissed' });
  await settle();
  release();
  await settle();
  assert.match(text(context.els.detail.innerHTML), /Contributions are unavailable\. Try again shortly\. Try again/);
  assert.doesNotMatch(text(context.els.detail.innerHTML), /Tide 1/);
});

test('an album with one thing to contribute opens it, one with several lists them, one with none says so', async () => {
  const context = loadContext({
    'GET /api/contributions/about?album_key=one': { body: { items: [row(4)] } },
    'GET /api/contributions/4': { body: { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT } },
    'GET /api/contributions/about?album_key=more': { body: { items: [row(4), row(5, { kind: 'aliases' })] } },
    'GET /api/contributions/about?album_key=none': { body: { items: [] } },
  });
  const { log } = context;
  for (const key of ['one', 'more', 'none']) {
    assert.equal(context.handleContributionEvent(click({ 'data-contribute': 'album_key', 'data-contribute-value': key })), true);
    await settle();
  }
  assert.deepEqual(log.dialogs.map((dialog) => dialog.title), ['Add to MusicBrainz', 'Add to or fix in MusicBrainz']);
  assert.match(text(log.dialogs[1].contentHtml), /Missing album.*Aliases/);
  assert.deepEqual(log.toasts, ['Nothing to add or fix on MusicBrainz here.']);
});

test('the button is there only for whoever may contribute', () => {
  assert.match(loadContext().buildContributionButtonHtml('album_key', 'a"b'), /data-contribute="album_key" data-contribute-value="a&quot;b"/);
  assert.equal(loadContext().buildContributionButtonHtml('album_key', ''), '');
  assert.equal(loadContext({}, { allowed: false }).buildContributionButtonHtml('album_key', 'a'), '');
});

test('Problematic Files offers the button for what MusicBrainz lacks, never for a Discogs label alone', () => {
  const source = fs.readFileSync(path.join(js, 'runtime/utility-list-builders.js'), 'utf8');
  const from = source.indexOf('const MUSICBRAINZ_CONTRIBUTION_LABELS');
  const context = vm.createContext({ MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL: 'MBID: Album not found',
    MUSICBRAINZ_EDITION_MISSING_LABEL: 'MBID: Edition missing on MusicBrainz', buildContributionButtonHtml: (by, value) => `<button>${by}=${value}</button>` });
  vm.runInContext(`${source.slice(from, source.indexOf('// "MBID: Rare edition"', from))}; this.build = buildMusicBrainzContributeHtml;`, context);
  const album = { musicbrainz_album_key: 'k' };
  for (const label of ['MBID: Album not found', 'MBID: Edition missing on MusicBrainz',
    'MBID: Remote info update needed', 'MBID: Unknown album type']) {
    assert.match(context.build(album, ['Missing cover art', label]), /<button>album_key=k<\/button>/, label);
  }
  for (const label of ['Discogs: Missing the album', 'Discogs: Missing the edition', 'Discogs: Remote info update needed', 'Missing cover art']) {
    assert.equal(context.build(album, [label]), '', label);
  }
});

// Request-capture contract (tests/ci/bounded-interactions.json): the helper takes its target at runtime.
const { measureInteractionContract } = require('../helpers/request-capture');

test('request capture: contributions reach only their own endpoints, one page or one item at a time', async () => {
  await measureInteractionContract('js:runtime/musicbrainz-contributions.js#readContributions', {
    setup: (count) => loadContext({
      'GET /api/contributions?view=open': { body: { items: Array.from({ length: Math.min(count, 50) }, (_, index) => row(index + 1)),
        next: count > 50 ? { title: 'tide 50', id: 50 } : null, counts: { add_release: count }, most_counted: 1000 } },
      'GET /api/contributions/about?album_key=a': { body: { items: [row(1)] } },
      'GET /api/contributions/1': { body: { ...row(1), chosen_fields: null, draft: RELEASE_DRAFT } },
      'PUT /api/contributions/1/state': { body: row(1, { state: 'prepared' }) },
    }),
    act: async (context) => {
      const { log } = context;
      const before = log.requests.length;
      await context.loadUtilityContributions();
      void context.openContributionsAbout('album_key', 'a');
      await settle();
      log.dialogs.at(-1).answer('prepared');
      await settle();
      const requests = log.requests.slice(before).map(([key]) => { const [method, url] = key.split(' '); return { method, url }; });
      assert.deepEqual(requests.map(({ url }) => url), ['/api/contributions?view=open', '/api/contributions/about?album_key=a',
        '/api/contributions/1', '/api/contributions/1/state']);
      return { requests };
    },
  });
});
