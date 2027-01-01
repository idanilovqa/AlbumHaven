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
const SERIES_DRAFT = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/musicbrainz_contributions/series_draft.json'), 'utf8'));
const RELATIONSHIP_DRAFT = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/musicbrainz_contributions/relationship_draft.json'), 'utf8'));
const MANAGE = 'library.musicbrainz_contributions.manage';
const ARTIST = '11111111-1111-4111-8111-111111111111';
const row = (id, overrides = {}) => ({ id, kind: 'add_release', title: `Tide ${id}`, artist: 'Lantern Choir', state: 'new', state_at: null, view: 'open', ...overrides });
const plain = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let turn = 0; turn < 8; turn += 1) await new Promise((resolve) => setImmediate(resolve)); };
const text = (html) => html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

function loadContext(responses = {}, { allowed = true, location } = {}) {
  const log = { requests: [], dialogs: [], toasts: [], forms: [], opened: [], copied: [], footer: null };
  const element = (tag) => ({ tag, children: [], append(child) { this.children.push(child); }, remove() { this.removed = true; },
    submit() { log.forms.push({ ...this, inputs: this.children.map(({ name, value }) => [name, value]) }); } });
  const els = { overlay: {}, sidebarLabel: {}, list: { innerHTML: '' }, detail: { innerHTML: '', querySelector: () => null, contains: () => false } };
  const context = vm.createContext({
    console, module: { exports: {} }, URLSearchParams, log, els, activeAppFormDialog: null,
    ...(location ? { location, crypto: require('node:crypto').webcrypto } : {}),
    state: { utility: { activeTab: 'contributions' } },
    AlbumHavenCapabilities: { allows: (action) => allowed && action === MANAGE },
    document: { createElement: element, body: { append() {} }, getElementById: () => null },
    navigator: { clipboard: { writeText: async (value) => { log.copied.push(value); } } },
    open: (...args) => log.opened.push(args),
    escapeHtml: (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    buildUtilitySectionHeading: (title) => `<h4>${title}</h4>`,
    buildGalleryBarContentsHtml: ({ leadingHtml, title, summary, actionsHtml = '' }) => `${leadingHtml}<h1>${title}</h1><span>${summary}</span>${actionsHtml}`,
    getUtilityModalElements: () => els,
    showToast: (message) => log.toasts.push(message),
    mountUtilityPageFooter: (tab, options) => { log.footer = { tab, ...options }; return {}; },
    unmountUtilityPageFooter: () => { log.footer = null; },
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

// A click inside the review: the page's own block is around every control.
function within(attributes) {
  const event = click(attributes);
  const { target } = event;
  return { ...event, target: { ...target, closest: (selector) => (selector === '[data-contribution-review-view]' ? target : target.closest(selector)) } };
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
    ['edit_note', 'Sources:\nhttps://www.discogs.com/release/4501\nThe tags of a digital copy'],
  ]);
});

test('an edit note the user changed goes as typed, and an emptied one is not sent', () => {
  const context = loadContext();
  const note = (typed) => plain(context.composeContributionForm(RELEASE_DRAFT, chosenByDefault(RELEASE_DRAFT), null, typed).inputs)
    .filter(([name]) => name === 'edit_note');
  assert.deepEqual(note(' From the booklet.\r\nSee the scan. '), [['edit_note', 'From the booklet.\nSee the scan.']]);
  assert.deepEqual(note('  '), []);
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
  const html = context.buildContributionReviewHtml(item.draft, context.contributionChoice(item));
  // Each value's own block: its switch, the value in a box, then where it is from.
  const block = (value) => html.split('<div class="contribution-review__field"').find((part) => part.includes(`value="${value}"`));
  assert.match(block('https://shop.example/quiet-tide'), /aria-checked="false"/);
  assert.match(text(block('https://shop.example/quiet-tide')), /From shop\.example Only one web page says this\./);
  assert.match(text(block('Quiet Tide')), /Title From Discogs , The files&#39; tags/);
  const kept = context.contributionChoice({ ...item, chosen_fields: ['title', 'gone', 'page-https://shop.example/quiet-tide'] });
  assert.deepEqual([...kept], ['title'], 'a saved review keeps what was left on, but what one page says starts off again');
});

// No explaining paragraphs: one line.
test('the review opens with one line saying what the button does, and no other prose', () => {
  const context = loadContext();
  const added = context.buildContributionReviewHtml({ ...RELEASE_DRAFT, notes: ['A note nobody is shown.'] }, new Set());
  const shown = (html) => text(html).replaceAll('&#39;', '\'');
  assert.equal(added.match(/<p /g).length, 1);
  assert.match(shown(added), /Opens MusicBrainz's Add Release page, filled in\./);
  assert.doesNotMatch(shown(added), /nobody is shown|has no info on this album|app's address/);
  const lines = {
    'Opens MusicBrainz\'s Add Artist page, filled in.': { mode: 'form', form: { method: 'get', url: 'https://musicbrainz.org/artist/create' } },
    'Opens this series on MusicBrainz for editing, with these changes filled in.': { mode: 'form', form: { method: 'get', url: `https://musicbrainz.org/series/${ARTIST}/edit` } },
    'Opens this release on MusicBrainz for editing. Copy these changes in there.': { mode: 'copy', page: `https://musicbrainz.org/release/${ARTIST}/edit` },
    'Opens this artist on MusicBrainz for editing. Copy these changes in there.': { mode: 'copy', page: `https://musicbrainz.org/artist/${ARTIST}/add-alias` },
    'Opens Discogs. Nothing is filled in.': { mode: 'link', page: 'https://www.discogs.com/release/4501' },
  };
  for (const [line, draft] of Object.entries(lines)) assert.equal(context.contributionOpensText(draft), line);
  assert.doesNotMatch(context.buildContributionCopiesHtml([]), /<p |nobody is shown/);
});

test('the review names the album, its artist and year, with the problem as a red label under them', async () => {
  const context = loadContext({ 'GET /api/contributions/4': { body: { ...row(4), year: 1994, chosen_fields: null, draft: RELEASE_DRAFT } } });
  assert.equal(context.contributionReviewHeader(), null);
  await context.openContributionReview(4, row(4));
  assert.deepEqual(plain(context.contributionReviewHeader()), { title: 'Tide 4', summary: 'Lantern Choir \u00b7 1994' });
  const html = context.els.detail.innerHTML;
  assert.match(text(html), /Tide 4 Lantern Choir \u00b7 1994 Album missing Add to MusicBrainz /);
  assert.match(html, /class="alert-label alert-label--error" data-alert-label="error">Album missing</);
});

test('a change nothing proves says so, and MusicBrainz is not opened for it', async () => {
  const why = 'Nothing outside the files confirms their titles, so no change is proposed.';
  const context = loadContext({ 'GET /api/contributions/7': { body: { ...row(7, { kind: 'tracklist' }), chosen_fields: null,
    draft: { mode: 'copy', page: `https://musicbrainz.org/release/${ARTIST}/edit`, fields: [], notes: ['How the page works.', why] } } } });
  await context.openContributionReview(7, row(7, { kind: 'tracklist' }));
  assert.equal(context.log.footer.canSave, false);
  assert.ok(text(context.els.detail.innerHTML).endsWith(why));
  assert.doesNotMatch(context.els.detail.innerHTML, /<textarea/);
});

test('on a phone every way back is a step in the page\u2019s history, which then closes the review', async () => {
  const context = loadContext({ 'GET /api/contributions/4': { body: { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT } },
    'GET /api/contributions?view=open': { body: { items: [row(4)], next: null, counts: { add_release: 1 }, most_counted: 1000 } } });
  const steps = [];
  context.openMobileUtilityDetail = (key) => steps.push(key);
  context.leaveMobileUtilityDetail = () => { steps.push('back'); return true; };
  await context.loadUtilityContributions();
  await context.openContributionReview(4, row(4));
  context.handleContributionEvent(click({ 'data-contribution-back': '1' }));
  context.log.footer.secondary.action();
  assert.deepEqual(steps, ['4', 'back', 'back']);
  assert.ok(context.contributionReviewHeader(), 'the review stays until the step is made');
  // What the step then does.
  context.showContributionReview('');
  assert.equal(context.contributionReviewHeader(), null);
  const read = context.log.requests.length;
  context.showContributionReview('4');
  context.showContributionReview('4');
  await settle();
  assert.equal(context.log.requests.length, read + 1, 'Forward reads the row once');
  assert.equal(context.contributionReviewHeader().title, 'Tide 4');
});

test('confirming opens the filled form in the click, then follows with the user’s word', async () => {
  const item = { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT };
  const context = loadContext({
    'GET /api/contributions/4': { body: item },
    'PUT /api/contributions/4/state': { body: row(4, { state: 'opened' }) },
  });
  const { log } = context;
  await context.openContributionReview(4, row(4));
  const enabled = [log.footer.canSave];
  for (const _press of [1, 2]) {
    context.handleContributionEvent(within({ 'data-contribution-choice': 0 }));
    enabled.push(log.footer.canSave);
  }
  assert.deepEqual(enabled, [true, false, true], 'a release needs its title');
  assert.equal(log.forms.length, 0, 'nothing opens before the user confirms');
  log.footer.primary.action();
  assert.equal(log.forms.length, 1, 'the form is submitted inside the click');
  const [form] = log.forms;
  assert.deepEqual([form.method, form.action, form.target, form.rel], ['post', 'https://musicbrainz.org/release/add', '_blank', 'noopener noreferrer']);
  assert.ok(!form.inputs.some(([name]) => name === 'redirect_uri' || name === 'make_votable'));
  await settle();
  assert.deepEqual(log.requests[1][1].state, 'opened');
  assert.ok(log.requests[1][1].fields.includes('title'));
  assert.equal(log.footer.primary.label, 'I submitted it');
  log.footer.primary.action();
  await settle();
  assert.deepEqual(log.requests[2], ['PUT /api/contributions/4/state', { state: 'submitted' }]);
});

test('a new release\'s form carries a keyed return address, and the server is told its key', async () => {
  const item = { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT };
  const context = loadContext({
    'GET /api/contributions/4': { body: item },
    'PUT /api/contributions/4/state': { body: row(4, { state: 'opened' }) },
  }, { location: { protocol: 'http:', origin: 'http://localhost:5000' } });
  const { log } = context;
  await context.openContributionReview(4, row(4));
  log.footer.primary.action();
  await settle();
  const back = log.forms[0].inputs.filter(([name]) => name === 'redirect_uri');
  assert.equal(back.length, 1);
  const [, key] = back[0][1].match(/^http:\/\/localhost:5000\/api\/contributions\/4\/returned\/([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/);
  assert.equal(log.requests[1][1].return_key, key, 'the server keeps the key of this opening');
  context.handleContributionEvent(within({ 'data-contribution-open': '1' }));
  assert.equal(log.forms[1].inputs.find(([name]) => name === 'redirect_uri')[1], back[0][1], 'opening the page again keeps the address');
  log.footer.secondary.action();
  await settle();
  assert.deepEqual(log.requests.slice(2).map(([key]) => key), ['GET /api/contributions?view=open'], 'no word, nothing more is saved: the list is read');

  // No address to return to (a page not served over http): the form goes without one.
  const packaged = loadContext({ 'GET /api/contributions/4': { body: item }, 'PUT /api/contributions/4/state': { body: row(4, { state: 'opened' }) } },
    { location: { protocol: 'tauri:', origin: 'tauri://localhost' } });
  await packaged.openContributionReview(4, row(4));
  packaged.log.footer.primary.action();
  await settle();
  assert.ok(!packaged.log.forms[0].inputs.some(([name]) => name === 'redirect_uri'));
  assert.ok(!('return_key' in packaged.log.requests[1][1]));

  // An artist's form is a GET, and MusicBrainz documents no return for it.
  const artist = { ...row(5, { kind: 'add_artist' }), chosen_fields: null,
    draft: { mode: 'form', form: { method: 'get', url: 'https://musicbrainz.org/artist/create' }, notes: [], fields: [
      { key: 'name', label: 'Name', value: 'Lantern Choir', inputs: [['edit-artist.name', 'Lantern Choir']], on: true, required: true, sources: [] }] } };
  assert.equal(loadContext({}, { location: { protocol: 'http:', origin: 'http://localhost:5000' } }).contributionReturn(artist), null);
});

test('the series page is opened with the chosen albums in its address, numbered without gaps', () => {
  const context = loadContext();
  const [numbered, single] = SERIES_DRAFT.fields;
  const address = (chosen) => {
    context.log.forms.length = 0;
    context.openContributionPage(SERIES_DRAFT, new Set(chosen.map(({ key }) => key)));
    const [form] = context.log.forms;
    assert.deepEqual([form.method, form.target, form.rel], ['get', '_blank', 'noopener noreferrer']);
    return `${form.action}?${new URLSearchParams(form.inputs)}`;
  };
  const page = 'https://musicbrainz.org/series/55555555-5555-4555-8555-555555555555/edit';
  const type = '01018437-91d8-36b9-bf89-3f885d53b5bd';
  assert.equal(address([numbered]), `${page}?rels.0.type=${type}&rels.0.target=66666666-6666-4666-8666-666666666666`
    + '&rels.0.attributes.0.type=a59c5830-5ec7-38fe-9a21-c7ea54f6650a&rels.0.attributes.0.text_value=18'
    + '&edit-series.edit_note=Sources%3A%0Ahttps%3A%2F%2Fbook.example%2Flist%0Ahttps%3A%2F%2Fshop.example%2Flist');
  assert.equal(address([single]), `${page}?rels.0.type=${type}&rels.0.target=77777777-7777-4777-8777-777777777777`
    + '&edit-series.edit_note=Sources%3A%0Ahttps%3A%2F%2Fbook.example%2Flist');
  assert.match(address([numbered, single]), /rels\.1\.target=77777777-7777-4777-8777-777777777777/);
  assert.deepEqual(plain(context.contributionCopies(SERIES_DRAFT, new Set([numbered.key]))), [], 'the page holds everything');
});

test('the page of an album is opened with its chosen type, and told to choose no secondary type', () => {
  const context = loadContext();
  const draft = { mode: 'form', form: { method: 'get', url: `https://musicbrainz.org/release-group/${ARTIST}/edit`, note: 'edit-release-group.edit_note' }, notes: [], fields: [
    { key: 'type', label: 'Album type', value: 'Single', current: 'Album + Live', on: true, weak: null, problem: null, others: [], required: false, needs: null, item: null,
      sources: [{ kind: 'owner', name: 'Set by you' }], inputs: [['edit-release-group.primary_type_id', '2'], ['edit-release-group.secondary_type_ids', '']] }] };
  const shown = text(context.buildContributionReviewHtml(draft, new Set(['type'])));
  assert.match(shown, /Opens this album on MusicBrainz for editing, with these changes filled in\./);
  assert.match(shown, /On MusicBrainz now: Album \+ Live From Set by you/);
  context.openContributionPage(draft, new Set(['type']));
  const [form] = context.log.forms;
  assert.deepEqual([form.method, `${form.action}?${new URLSearchParams(form.inputs)}`], ['get', `https://musicbrainz.org/release-group/${ARTIST}/edit`
    + '?edit-release-group.primary_type_id=2&edit-release-group.secondary_type_ids=&edit-release-group.edit_note=Sources%3A%0ASet+by+hand%2C+without+a+source']);
  assert.deepEqual(plain(context.contributionCopies(draft, new Set(['type']))), [], 'the page holds everything');
});

test('a missing relationship opens its review from its entry, adds the member on the band\'s page and keeps nothing', async () => {
  const answer = { id: '90:82', kind: 'artist_relationship', title: 'Tidewater', artist: '', chosen_fields: null, draft: RELATIONSHIP_DRAFT };
  const context = loadContext({ 'GET /api/contributions/relationships/90%3A82': { body: answer } });
  const { log, els } = context;
  context.handleContributionEvent(click({ 'data-contribute': 'relationship', 'data-contribute-value': '90:82' }));
  assert.deepEqual([log.footer.primary.label, log.footer.canSave], ['Add to MusicBrainz', false], 'on screen at the click');
  await settle();
  assert.match(text(els.detail.innerHTML), /Tidewater.*MBID: Missing relationship.*Opens this artist on MusicBrainz for editing, with these changes filled in\./);
  assert.match(text(els.detail.innerHTML), /From Tidewater on Discogs , Ada Birk on Discogs/);
  assert.deepEqual([log.footer.secondary.label, log.footer.primary.label, log.footer.canSave], ['Back', 'Add to MusicBrainz', true]);
  log.footer.primary.action();
  await settle();
  const [form] = log.forms;
  assert.equal(`${form.method} ${form.action}?${new URLSearchParams(form.inputs)}`, 'get https://musicbrainz.org/artist/88888888-8888-4888-8888-888888888888/edit'
    + '?rels.0.type=5be4c609-9afa-4ea0-910b-12ffb71e3821&rels.0.target=99999999-9999-4999-8999-999999999999&rels.0.backward=1&rels.0.ended=1'
    + '&edit-artist.edit_note=Sources%3A%0Ahttps%3A%2F%2Fwww.discogs.com%2Fartist%2F90%0Ahttps%3A%2F%2Fwww.discogs.com%2Fartist%2F82');
  assert.match(text(els.detail.innerHTML), /MusicBrainz is open in a new tab.*goes once MusicBrainz has the relationship and this library has read it/);
  // There is no row to mark, so nothing asks whether it was submitted.
  assert.deepEqual([log.footer.secondary, log.footer.primary.label], [false, 'Done']);
  assert.deepEqual(log.requests, [['GET /api/contributions/relationships/90%3A82']]);
  // A phone's step forward in its history names it by the same pair.
  context.closeContributionReview();
  context.showContributionReview('90:82');
  await settle();
  assert.equal(log.requests.filter(([key]) => key.endsWith('/relationships/90%3A82')).length, 2);
});

test('a series takes 20 albums at a time, and its address stays short whatever the lists are called', () => {
  const context = loadContext();
  const [album] = SERIES_DRAFT.fields;
  const fields = Array.from({ length: 21 }, (_, index) => ({ ...album, key: `album:${index}`, item: `${index}`,
    sources: Array.from({ length: 5 }, (_each, page) => ({ kind: 'web', name: `${page}`, url: `https://book.example/${'x'.repeat(200)}/${index}/${page}` })) }));
  const draft = { ...SERIES_DRAFT, fields };
  const keys = fields.map(({ key }) => key);
  assert.equal(context.contributionIsReady(draft, new Set(keys)), false);
  assert.equal(context.contributionIsReady(draft, new Set(keys.slice(1))), true);
  assert.equal(context.contributionIsReady(draft, new Set()), false);
  const { url, inputs } = context.composeContributionForm(draft, new Set(keys.slice(1)));
  assert.ok(`${url}?${new URLSearchParams(plain(inputs))}`.length < 6500);
});

test('a submitted row says whether MusicBrainz made the release, and opens it', () => {
  const context = loadContext();
  const made = '22222222-2222-4222-8222-222222222222';
  const rows = [row(1, { view: 'submitted', state: 'submitted', returned_mbid: made }), row(2, { view: 'submitted', state: 'submitted', returned_mbid: null })];
  const html = context.buildContributionTableHtml('contributions', rows);
  assert.match(text(html), /Tide 1 Created on MusicBrainz .*Open release.*Tide 2 Waiting for MusicBrainz/);
  assert.doesNotMatch(html, /MusicBrainz source has it/, 'a cell holds its label alone');
  vm.runInContext(`contributions.view = 'submitted'; contributions.items = ${JSON.stringify(rows)}`, context);
  assert.equal(text(context.buildContributionListHtml()).split('An album is matched to its new release here').length, 2, 'said once, under the rows');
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
  await context.openContributionReview(5, row(5, { kind: 'aliases' }));
  log.footer.primary.action();
  assert.deepEqual(plain(log.opened), [[draft.page, '_blank', 'noopener,noreferrer']]);
  assert.equal(log.forms.length, 0);
  await settle();
  assert.match(text(context.els.detail.innerHTML), /Alias L\. Quire Edit note Sources: https:\/\/www\.discogs\.com\/artist\/77/);
  context.handleContributionEvent(within({ 'data-contribution-copy': 0 }));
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
  await context.openContributionReview(6, row(6, { kind: 'discogs_facts' }));
  assert.deepEqual([log.footer.primary.label, log.footer.canSave], ['Open Discogs', true]);
  log.footer.primary.action();
  await settle();
  assert.deepEqual([log.opened.length, log.footer], [1, null]);
  assert.deepEqual(log.requests.map(([key]) => key), ['GET /api/contributions/6', 'GET /api/contributions?view=open'], 'the row, and the list behind it');
});

test('the search box narrows the list on the server, once per different search, and finds a kind by its name', async () => {
  const row = (id, title) => ({ id, kind: 'add_release', title, artist: 'Lantern Choir', state: 'new', state_at: null, view: 'open' });
  const page = (items, counts) => ({ body: { items, next: null, counts, filling: null, most_counted: 1000 } });
  const context = loadContext({
    'GET /api/contributions?view=open': page([row(1, 'Tide'), row(2, 'Kelp')], { add_release: 2 }),
    'GET /api/contributions?view=open&q=%D0%A2%D0%B8%D1%85': page([row(3, 'Тихий Прилив')], { add_release: 1 }),
    'GET /api/contributions?view=open&q=ARTIST+MIS&q_kinds=add_artist': page([], {}),
  });
  const { log, els } = context;
  await context.loadUtilityContributions();
  // Too short to narrow anything: nothing is asked.
  context.state.utility.contributionsSearchQuery = ' Т ';
  assert.equal(context.searchContributions(), null);
  context.state.utility.contributionsSearchQuery = ' Тих ';
  await context.searchContributions();
  assert.match(text(els.detail.innerHTML), /Тихий Прилив/);
  assert.doesNotMatch(text(els.detail.innerHTML), /Kelp/);
  assert.deepEqual([...context.contributionKindFilter().options], ['Album missing'], 'the kinds offered are of what was found');
  assert.equal(context.searchContributions(), null, 'the same search is not read again');
  assert.equal(log.requests.length, 2);
  // A kind's name is matched here, where the names are, in any letter case.
  context.state.utility.contributionsSearchQuery = 'ARTIST  MIS';
  await context.searchContributions();
  assert.match(text(els.detail.innerHTML), /Nothing here matches the search\./);
  context.state.utility.contributionsSearchQuery = '';
  await context.searchContributions();
  assert.match(text(els.detail.innerHTML), /Tide.*Kelp/);
  assert.equal(log.requests.length, 4);
});

test('the list reads one page at a time and names its kinds with their counts', async () => {
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(1), row(2, { state: 'opened' })], next: { title: 'tide 2', id: 2 }, counts: { add_release: 1001, aliases: 3 }, most_counted: 1000 } },
    'GET /api/contributions?view=open&after_title=tide+2&after_id=2': { body: { items: [row(3)], next: null, counts: null, most_counted: 1000 } },
    'GET /api/contributions?view=open&kind=aliases': { body: { items: [row(9, { kind: 'aliases' })], next: null, counts: { add_release: 1001, aliases: 3 }, most_counted: 1000 } },
  });
  const { els, log } = context;
  await context.loadUtilityContributions();
  // The kinds are the search box's filter, by name; none is picked at the start.
  assert.deepEqual(JSON.parse(JSON.stringify(context.contributionKindFilter())), { options: ['Album missing', 'Aliases missing'], selected: [], title: 'Filter by kind of problem' });
  assert.equal(els.list.innerHTML, '');
  assert.match(els.detail.innerHTML, /aria-label="Add to MusicBrainz"[^>]*>\s*(<[^>]+>\s*)*Add\s*</, 'the row button is short, named in full');
  assert.match(text(els.detail.innerHTML), /Tide 2 Opened .*I submitted it/);
  assert.doesNotMatch(els.detail.innerHTML, /Show more|data-contributions-more/, 'the next page comes by itself');
  // The shared list says its end is near, twice before the page is there: one request.
  void context.loadContributionPage({ more: true });
  void context.loadContributionPage({ more: true });
  assert.match(text(els.detail.innerHTML), /Tide 2.*Loading…/);
  await settle();
  assert.match(text(els.detail.innerHTML), /Tide 1.*Tide 3/);
  assert.doesNotMatch(text(els.detail.innerHTML), /Loading…|Show more/);
  await context.loadContributionPage({ more: true });
  assert.equal(log.requests.length, 2, 'one request for the next page, none after the last');
  void context.toggleContributionKind('Aliases missing');
  assert.equal(context.chooseContributionList({ kinds: ['aliases'] }), null, 'the kinds already shown are not read again');
  await settle();
  assert.equal(log.requests.length, 3);
  assert.deepEqual([...context.contributionKindFilter().selected], ['Aliases missing']);
  assert.doesNotMatch(text(els.detail.innerHTML), /Tide 1 /);
});

test('the list says how far its first fill is, and stops saying so once it is done', async () => {
  const page = (filling) => ({ body: { items: [row(1)], next: null, counts: { add_release: 1 }, filling, most_counted: 1000 } });
  const context = loadContext({ 'GET /api/contributions?view=open': page({ done: 1200, total: 13400 }),
    'GET /api/contributions?view=submitted': page(null) });
  await context.loadUtilityContributions();
  assert.match(text(context.els.detail.innerHTML), /Still listing what this library can contribute: 1,200 of 13,400 checked/);
  await context.chooseContributionList({ view: 'submitted' });
  assert.doesNotMatch(text(context.els.detail.innerHTML), /Still listing/);
});

test('a row said to be submitted leaves its view without reading the list again, and nothing puts one away', async () => {
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(1), row(2)], next: null, counts: { add_release: 2 }, most_counted: 1000 } },
    'PUT /api/contributions/1/state': { body: row(1, { state: 'submitted', view: 'submitted' }) },
  });
  await context.loadUtilityContributions();
  assert.doesNotMatch(context.els.detail.innerHTML, /Dismiss|Take back|data-contribution-dismiss/);
  assert.equal(context.handleContributionEvent(click({ 'data-contribution-dismiss': '1' })), false);
  context.handleContributionEvent(click({ 'data-contribution-submitted': '1' }));
  await settle();
  assert.deepEqual(context.log.requests.at(-1), ['PUT /api/contributions/1/state', { state: 'submitted' }]);
  assert.doesNotMatch(text(context.els.detail.innerHTML), /Tide 1 /);
  assert.equal(context.els.list.innerHTML, '', 'the kinds are the search box\'s filter, not a list beside the rows');
});

test('a late answer never replaces the view chosen since, and a failure offers to try again', async () => {
  let release;
  const context = loadContext({
    'GET /api/contributions?view=open': () => new Promise((resolve) => { release = () => resolve({ body: { items: [row(1)], next: null, counts: {}, most_counted: 1000 } }); }),
    'GET /api/contributions?view=applied': { status: 503, body: { detail: 'The MusicBrainz editor is unavailable. Try again shortly.' } },
  });
  void context.loadUtilityContributions();
  await settle();
  void context.chooseContributionList({ view: 'applied' });
  await settle();
  release();
  await settle();
  assert.match(text(context.els.detail.innerHTML), /The MusicBrainz editor is unavailable\. Try again shortly\. Try again/);
  assert.doesNotMatch(text(context.els.detail.innerHTML), /Tide 1/);
});

test('a Problematic Files album with one thing to contribute opens it, one with several lists them, one with none says so', async () => {
  const context = loadContext({
    'GET /api/contributions/about?album_key=one': { body: { items: [row(4)] } },
    'GET /api/contributions/4': { body: { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT } },
    'GET /api/contributions/about?album_key=more': { body: { items: [row(4), row(5, { kind: 'aliases' })] } },
    'GET /api/contributions/about?album_key=none': { body: { items: [] } },
  });
  const { log } = context;
  const shown = [];
  for (const key of ['one', 'more', 'none']) {
    assert.equal(context.handleContributionEvent(click({ 'data-contribute': 'album_key', 'data-contribute-value': key })), true);
    await settle();
    shown.push(text(context.els.detail.innerHTML));
  }
  assert.match(shown[0], /Tide 4 Lantern Choir .*Title /);
  assert.match(shown[1], /Tide 4.*Tide 5/);
  assert.match(shown[2], /Show everything Nothing to add or fix on MusicBrainz here\./);
  assert.deepEqual(log.dialogs, [], 'no window opens over Settings');
  assert.deepEqual(log.toasts, []);
});

test('a further page takes its place in the list on screen, and one that cannot be read is not asked for again by itself', async () => {
  const drawn = [];
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(1), row(2)], next: { title: 'tide 2', id: 2 }, counts: { add_release: 9 }, most_counted: 1000 } },
    'GET /api/contributions?view=open&after_title=tide+2&after_id=2': { body: { items: [row(3)], next: { title: 'tide 3', id: 3 }, counts: null, most_counted: 1000 } },
    'GET /api/contributions?view=open&after_title=tide+3&after_id=3': { status: 503, body: { detail: 'Unavailable.' } },
  });
  const { log, els } = context;
  const body = { isConnected: true, children: [], insertAdjacentHTML() {} };
  els.detail.querySelector = (selector) => (selector === '#contributions .compact-data-table-body' ? body : null);
  // The shared list, which says at every render that its end is near.
  let lists = 0;
  context.ProblematicFilesVirtualList = { create: ({ onNearEnd }) => {
    lists += 1;
    return { dispose() {}, render(items, _selected, { footer }) { drawn.push([items.map(({ id }) => id), footer]); onNearEnd({}); } };
  } };
  await context.loadUtilityContributions();
  await settle();
  assert.deepEqual(log.requests.map(([key]) => key), ['GET /api/contributions?view=open',
    'GET /api/contributions?view=open&after_title=tide+2&after_id=2', 'GET /api/contributions?view=open&after_title=tide+3&after_id=3']);
  assert.deepEqual(plain(drawn.at(-1)), [[1, 2, 3], ''], 'the rows stay beside the message');
  assert.match(text(els.detail.innerHTML), /Unavailable\. Try again/);
  assert.equal(lists, 2, 'the pages went into the list on screen; only the message drew the tab again');
});

test('on a phone, where the page around Settings scrolls, a review opens at its top and Back returns to the list\'s place', async () => {
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(4), row(5)], next: null, counts: { add_release: 2 }, most_counted: 1000 } },
    'GET /api/contributions/4': { body: { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT } },
  });
  const { els } = context;
  const outlet = { scrollTop: 0 };
  els.overlay.classList = { contains: (name) => name === 'is-mobile-page' };
  context.document.getElementById = (id) => (id === 'mobile-page-outlet' ? outlet : null);
  await context.loadUtilityContributions();
  outlet.scrollTop = 310;
  context.handleContributionEvent(click({ 'data-contribution-review': '4' }));
  await settle();
  assert.equal(outlet.scrollTop, 0);
  assert.match(els.detail.innerHTML, /value="Quiet Tide"/);
  outlet.scrollTop = 120;
  context.handleContributionEvent(click({ 'data-contribution-back': '1' }));
  assert.equal(outlet.scrollTop, 310);
});

test('from Problematic Files the tab is on screen at the click, before the server has answered anything', async () => {
  const answers = {};
  const waits = (name) => () => new Promise((resolve) => { answers[name] = resolve; });
  const context = loadContext({
    'GET /api/contributions/about?album_key=one': waits('about'),
    'GET /api/contributions/4': waits('item'),
    'GET /api/contributions?view=open': { body: { items: [row(1)], next: null, counts: { add_release: 1 }, most_counted: 1000 } },
  });
  const { log, els, state } = context;
  const requests = () => log.requests.map(([key]) => key);
  state.utility.activeTab = 'problematic-files';
  context.setUtilityActiveTab = (tab) => { state.utility.activeTab = tab; return tab; };
  context.renderUtilityModalContent = () => context.renderUtilityContributions();
  context.handleContributionEvent(click({ 'data-contribute': 'album_key', 'data-contribute-value': 'one' }));
  // Nothing was awaited: this is what the click itself drew.
  assert.equal(state.utility.activeTab, 'contributions');
  assert.match(text(els.detail.innerHTML), /MusicBrainz editor .*Show everything Loading…/);
  answers.about({ body: { items: [row(4)] } });
  await settle();
  assert.match(text(els.detail.innerHTML), /Tide 4 Lantern Choir .*Loading…/);
  assert.deepEqual(requests(), ['GET /api/contributions/about?album_key=one', 'GET /api/contributions/4'], 'the whole list is not read behind it');
  answers.item({ body: { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT } });
  await settle();
  assert.match(els.detail.innerHTML, /value="Quiet Tide"/);
  context.handleContributionEvent(click({ 'data-contribution-back': '1' }));
  await settle();
  assert.match(text(els.detail.innerHTML), /Tide 1/);
  assert.equal(requests().at(-1), 'GET /api/contributions?view=open');
});

test('an album whose contributions cannot be read says so in the tab and is asked for again, and a late answer takes no view over', async () => {
  let answer = { status: 503, body: { detail: 'Unavailable.' } };
  let release;
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(1), row(2)], next: null, counts: { add_release: 2 }, most_counted: 1000 } },
    'GET /api/contributions/about?album_key=one': () => answer,
    'GET /api/contributions/about?album_key=late': () => new Promise((resolve) => { release = resolve; }),
  });
  const { els, state } = context;
  await context.loadUtilityContributions();
  await context.openContributionsAbout('album_key', 'one');
  assert.match(text(els.detail.innerHTML), /Unavailable\. Try again/);
  assert.doesNotMatch(text(els.detail.innerHTML), /Nothing to add|Loading/);
  answer = { body: { items: [row(4), row(5)] } };
  context.handleContributionEvent(click({ 'data-contributions-retry': '1' }));
  await settle();
  assert.match(text(els.detail.innerHTML), /Tide 4.*Tide 5/);

  void context.openContributionsAbout('album_key', 'late');
  context.handleContributionEvent(click({ 'data-contributions-all': '1' }));
  release({ body: { items: [row(6)] } });
  await settle();
  assert.match(text(els.detail.innerHTML), /Tide 1.*Tide 2/, 'the whole list, which the user chose since');

  // Another tab was chosen while it was read: it stays, and the rows wait in their own.
  void context.openContributionsAbout('album_key', 'late');
  state.utility.activeTab = 'appearance';
  els.detail.innerHTML = 'Appearance';
  release({ body: { items: [row(6)] } });
  await settle();
  assert.equal(els.detail.innerHTML, 'Appearance');
  assert.equal(state.utility.activeTab, 'appearance');
});

// The review takes the list's place in Settings.
test('the review opens in the tab at once from its row, fills in place, and Back leaves the list as it was', async () => {
  let answer;
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(4), row(5)], next: null, counts: { add_release: 2 }, most_counted: 1000 } },
    'GET /api/contributions/4': () => new Promise((resolve) => { answer = resolve; }),
    'PUT /api/contributions/4/state': { body: row(4, { state: 'opened' }) },
  });
  const { log, els } = context;
  await context.loadUtilityContributions();
  els.detail.scrollTop = 310;
  context.handleContributionEvent(click({ 'data-contribution-review': '4' }));
  // Before the server has answered: the view, its title and where it leads back to, and nothing to press yet.
  assert.match(els.detail.innerHTML, /data-contribution-back="1"/);
  assert.match(els.detail.innerHTML, /page-gallery-bar__back[^>]*data-contribution-back="1"/, 'the page header with its back arrow');
  assert.doesNotMatch(els.detail.innerHTML, /data-close-utility-modal/, 'the one X is the Settings window\'s own');
  assert.match(text(els.detail.innerHTML), /Tide 4 Lantern Choir .*Album missing.* Add to MusicBrainz Loading…/);
  assert.deepEqual([log.footer.tab, log.footer.secondary.label, log.footer.primary.label, log.footer.canSave, log.footer.actions],
    ['contributions', 'Back', 'Add to MusicBrainz', false, undefined]);
  assert.deepEqual(log.dialogs, []);
  answer({ body: { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT } });
  await settle();
  assert.match(text(els.detail.innerHTML), /Opens MusicBrainz&#39;s Add Release page, filled in\. Title /);
  assert.match(els.detail.innerHTML, /<input type="text" readonly value="Quiet Tide" aria-label="Title">/, 'a value stands in a box');
  assert.match(text(els.detail.innerHTML), /A1\s+Ebb\s+3:20/, 'a disc is one table of its tracks');
  assert.deepEqual([log.footer.canSave, log.footer.secondary.label, log.footer.primary.label], [true, 'Back', 'Add to MusicBrainz']);
  assert.match(els.detail.innerHTML, /<span>Edit note<\/span><textarea[^>]*data-contribution-note="1"/);
  // A release needs its title: the footer's button follows the switches.
  context.handleContributionEvent(within({ 'data-contribution-choice': 0 }));
  assert.equal(log.footer.canSave, false);
  context.handleContributionEvent(within({ 'data-contribution-choice': 0 }));
  assert.equal(log.footer.canSave, true);
  // The form goes inside the click; what is left to do takes the review's place, with the user's word in the footer.
  log.footer.primary.action();
  assert.equal(log.forms.length, 1);
  assert.match(text(els.detail.innerHTML), /MusicBrainz is open in a new tab|Copy these into MusicBrainz/);
  assert.deepEqual([log.footer.secondary.label, log.footer.primary.label], ['Not yet', 'I submitted it']);
  await settle();
  assert.equal(log.requests.at(-1)[1].state, 'opened');
  context.handleContributionEvent(click({ 'data-contribution-back': '1' }));
  assert.equal(log.footer, null);
  assert.match(text(els.detail.innerHTML), /Tide 4.*Tide 5/);
  assert.equal(els.detail.scrollTop, 310);
  assert.equal(log.requests.filter(([key]) => key.startsWith('GET /api/contributions?')).length, 1, 'the list is not read again');
  assert.deepEqual(log.dialogs, []);
});

test('from Problematic Files one thing opens its review in the tab, and several are listed there alone', async () => {
  const context = loadContext({
    'GET /api/contributions?view=open': { body: { items: [row(1), row(2)], next: null, counts: { add_release: 2 }, most_counted: 1000 } },
    'GET /api/contributions/about?album_key=one': { body: { items: [row(4)] } },
    'GET /api/contributions/4': { body: { ...row(4), chosen_fields: null, draft: RELEASE_DRAFT } },
    'GET /api/contributions/about?album_key=more': { body: { items: [row(4), row(5, { kind: 'aliases' })] } },
  });
  const { log, els } = context;
  await context.loadUtilityContributions();
  await context.openContributionsAbout('album_key', 'one');
  assert.match(text(els.detail.innerHTML), /Tide 4 Lantern Choir .*Add to MusicBrainz .*Title /);
  assert.match(els.detail.innerHTML, /value="Quiet Tide"/);
  context.handleContributionEvent(click({ 'data-contribution-back': '1' }));
  await context.openContributionsAbout('album_key', 'more');
  assert.match(text(els.detail.innerHTML), /Show everything .*Tide 4.*Album missing.*Tide 5.*Aliases/);
  assert.doesNotMatch(text(els.detail.innerHTML), /Tide 1/);
  context.handleContributionEvent(click({ 'data-contributions-all': '1' }));
  assert.match(text(els.detail.innerHTML), /Tide 1.*Tide 2/);
  assert.deepEqual(log.dialogs, []);
});

test('the button is there only for whoever may contribute', () => {
  assert.match(loadContext().buildContributionButtonHtml('album_key', 'a"b'), /data-contribute="album_key" data-contribute-value="a&quot;b"/);
  assert.equal(loadContext().buildContributionButtonHtml('album_key', ''), '');
  assert.equal(loadContext({}, { allowed: false }).buildContributionButtonHtml('album_key', 'a'), '');
});

// The entry is in Problematic Files only, not on Album Details or anywhere else.
test('nothing but Problematic Files offers a way into Contribute', () => {
  const offers = /buildContributionButtonHtml\(|contributionButton\(|openContributionsAbout\(|data-contribute\b|musicbrainz-contribute/;
  const runtime = path.join(js, 'runtime');
  const offering = fs.readdirSync(runtime).filter((name) => name.endsWith('.js')
    && offers.test(fs.readFileSync(path.join(runtime, name), 'utf8'))).sort();
  assert.deepEqual(offering, ['musicbrainz-contributions.js', 'utility-list-builders.js']);
  for (const name of ['album-details-components.js', 'song-info.js', 'gallery-main-interactions.js', 'musicbrainz-lookups.js', 'modal-and-overlay-helpers.js']) {
    assert.doesNotMatch(fs.readFileSync(path.join(runtime, name), 'utf8'), /Add to or fix in MusicBrainz|Add to MusicBrainz|Fix in MusicBrainz/, name);
  }
});

test('Problematic Files offers the button for what MusicBrainz lacks, never for a Discogs label alone', () => {
  const context = vm.createContext({ console, URL, state: { utility: {} }, document: { getElementById: () => null, querySelector: () => null }, typesAllowed: true });
  context.window = context;
  context.AlbumHavenCapabilities = { allows: (action) => (action === 'library.artist_subsections.manage' ? context.typesAllowed : true) };
  context.openGalleryAlbumTypeEditor = () => {};
  for (const file of ['button-component.js', 'navigation-tree.js', ...['markup-format-helpers', 'alert-components', 'compact-data-table',
    'utility-list-builders', 'problematic-detail-builders', 'musicbrainz-contributions'].map((name) => `runtime/${name}.js`)]) {
    vm.runInContext(fs.readFileSync(path.join(js, file), 'utf8'), context, { filename: file });
  }
  const footer = (labels, options) => context.buildMusicBrainzAlbumFooterHtml({ musicbrainz_album_key: 'k', problem_reasons: labels }, options);
  const buttons = (labels, options) => [...footer(labels, options)
    .matchAll(/<button[^>]*class="([^"]*)"([^>]*)>.*?__content">([^<]*)</g)]
    .map(([, classes, attributes, label]) => `${label}${classes.includes('utility-detail-apply') ? ' (solid)' : ''}${/data-contribute="album_key" data-contribute-value="k"/.test(attributes) ? ' k' : ''}`);
  // The solid button stands last, and is hollow among an album's other problems.
  assert.deepEqual(buttons(['Missing cover art', 'MBID: Edition missing on MusicBrainz']), ['Add to MusicBrainz (solid) k']);
  assert.deepEqual(buttons(['MBID: Edition missing on MusicBrainz'], { beside: true }), ['Add to MusicBrainz k']);
  assert.deepEqual(buttons(['MBID: Remote info update needed']), ['Fix in MusicBrainz (solid) k']);
  assert.deepEqual(buttons(['MBID: Unknown album type']), ['Choose type', 'Fix in MusicBrainz (solid) k']);
  assert.deepEqual(buttons(['MBID: Edition missing on MusicBrainz', 'MBID: Remote info update needed']), ['Add to or fix in MusicBrainz (solid) k']);
  for (const label of ['Discogs: Missing the album', 'Discogs: Missing the edition', 'Discogs: Remote info update needed', 'Missing cover art']) {
    assert.equal(footer([label]), '', label);
  }
  assert.equal(context.buildMusicBrainzAlbumFooterHtml({ problem_reasons: ['MBID: Edition missing on MusicBrainz'] }), '', 'an album without its key');
  // Whoever may not give a type has no button that refuses.
  context.typesAllowed = false;
  assert.deepEqual(buttons(['MBID: Edition missing on MusicBrainz', 'MBID: Unknown album type']), ['Add to or fix in MusicBrainz (solid) k']);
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
      'PUT /api/contributions/1/state': { body: row(1, { state: 'opened' }) },
    }),
    act: async (context) => {
      const { log } = context;
      const before = log.requests.length;
      await context.loadUtilityContributions();
      void context.openContributionsAbout('album_key', 'a');
      await settle();
      log.footer.primary.action();
      await settle();
      const requests = log.requests.slice(before).map(([key]) => { const [method, url] = key.split(' '); return { method, url }; });
      assert.deepEqual(requests.map(({ url }) => url), ['/api/contributions?view=open', '/api/contributions/about?album_key=a',
        '/api/contributions/1', '/api/contributions/1/state']);
      return { requests };
    },
  });
});
