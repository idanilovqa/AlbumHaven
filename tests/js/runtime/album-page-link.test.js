// Problematic Files' connected resources of an album: the list, the field that adds a page or release, pasted text, and
// the resource its tags come from (services/album_given_page.py, services/album_connected_resources.py).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { measureScalePair, createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');

const repoRoot = path.join(__dirname, '..', '..', '..');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));
const PAGE = '/api/musicbrainz/albums/identity/web-page';
const IDENTITY = '/api/musicbrainz/albums/identity';
const URL_GIVEN = 'https://lanterns.example/amber';
const RELEASE = '22222222-2222-4222-8222-222222222222';
const FIT = { title: 'Amber Cedar', artist: 'The Lantern Choir', files: 4, listed: 4, same: 1, by_title: 0, apart: [], apart_count: 0, has_lengths: true, from_search: false };
const NONE = { state: null, url: null, message: null, fit: null, connected: null };
const resource = (change = {}) => ({ source: 'web', reference: URL_GIVEN, url: URL_GIVEN, site: 'lanterns.example', icon: null, title: 'Amber Cedar',
  how: 'added by you', removable: true, tag_source: false, tag_source_by: null, has_tracks: true, note: null, ...change });
const CONNECTED = { ...NONE, connected: { url: URL_GIVEN, site: 'lanterns.example' }, resources: [resource()] };
const THREE = [
  resource({ source: 'musicbrainz', reference: RELEASE, url: `https://musicbrainz.org/release/${RELEASE}`, site: 'MusicBrainz', how: 'found by the app',
    removable: false, tag_source: true, tag_source_by: 'app' }),
  resource({ source: 'discogs', reference: '4411', url: 'https://www.discogs.com/release/4411', site: 'Discogs', how: 'found by the app', removable: false }),
  resource({ how: 'pasted by you' }),
];
const camel = (name) => name.replace(/-(\w)/g, (_, letter) => letter.toUpperCase());
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/&#39;/g, "'").replace(/\s+/g, ' ').trim();

// ``answers``: by "METHOD path", one body or the bodies of one call after another; an Error's text is a refusal.
function open(link, { answers = {}, item = {}, allows = () => true } = {}) {
  const album = { key: 'musicbrainz-album:k1', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'k1', name: 'Amber Cedar',
    problem_reasons: ['MBID: Missing tracks'], musicbrainz_link: link, musicbrainz_resources: [], ...item };
  const requests = [];
  const toasts = [];
  const timers = [];
  let timerIds = 0;
  const page = { html: '', renders: 0, panels: 0, kept: [] };
  const dialogs = [];
  const held = {};
  const detail = { addEventListener: (name, run) => { held[name] = run; }, querySelector: (selector) => (selector === '[data-album-link]' && page.html.includes('data-album-link="k1"')
    ? { dataset: { albumLink: 'k1' }, contains: () => false, set innerHTML(html) { page.panels += 1; page.html = html; } } : null) };
  const context = {
    console, ButtonComponent, URL, Date, AlbumHavenCapabilities: { allows }, state: { utility: { problematicFiles: [album], selectedProblematicKey: album.key } },
    document: { getElementById: () => null, querySelector: () => null },
    setTimeout: (run, delay) => { timerIds += 1; timers.push({ run, delay, id: timerIds }); return timerIds; },
    clearTimeout: (id) => { const at = timers.findIndex((timer) => timer.id === id); if (at >= 0) timers.splice(at, 1); },
    keepProblematicDetailShown: (_pane, before, after) => page.kept.push([before, after]),
    showToast: (message, severity) => toasts.push([severity, message]),
    getUtilityModalElements: () => ({ detail, overlay: page.overlay }),
    // The shared dialogs: what each was opened with, and the answer the test gives it.
    showAppFormDialog: (options) => new Promise((resolve) => { dialogs.push({ options, resolve }); }),
    musicBrainzCorrectionListItems: () => [],
    showAppConfirmDialog: async (options) => { dialogs.push({ options }); return true; },
    fetch: async (url, options = {}) => {
      const key = `${options.method || 'GET'} ${url.split('?')[0]}`;
      requests.push([key, options.body ? JSON.parse(options.body) : url.split('?')[1]]);
      const body = Array.isArray(answers[key]) ? answers[key].shift() : answers[key];
      return body instanceof Error ? { ok: false, status: body.status || 400, json: async () => ({ detail: body.message }) }
        : { ok: true, status: 200, json: async () => structuredClone(body ?? {}) };
    },
  };
  context.window = context;
  vm.createContext(context);
  for (const file of ['markup-format-helpers', 'alert-components', 'compact-data-table', 'album-details-components', 'album-research',
    'utility-list-builders', 'problematic-detail-builders', 'album-page-link', 'musicbrainz-album-info']) {
    vm.runInContext(fs.readFileSync(path.join(repoRoot, `music_app/static/js/runtime/${file}.js`), 'utf8'), context, { filename: file });
  }
  context.renderProblematicFiles = () => {
    page.renders += 1;
    page.html = context.buildMusicBrainzAlbumSectionsHtml(album) + context.buildMatchedAlbumLinkHtml(album);
    context.followAlbumLink(album);
  };
  context.renderProblematicFiles();
  const settled = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise((resolve) => { setImmediate(resolve); }); };
  // The nodes of each of the panel's three fields, and the field itself.
  const fields = Object.fromEntries(['musicbrainz-album', 'discogs-release', 'web-page'].map((kind) => {
    const field = { '[data-detail-link-open]': { innerHTML: '' }, '[data-detail-link-connect]': { setAttribute() {}, closest: () => field },
      '[data-detail-link-helper]': { textContent: '', classList: { toggle() {} } }, querySelector: (selector) => field[selector], getAttribute: () => kind };
    return [kind, field];
  }));
  const panel = {};
  return {
    album, requests, toasts, timers, page, context, settled, fields, dialogs, held,
    // The open form dialog with its fields filled: whether Apply is free and what is said, and ``apply`` presses it.
    form: (values = {}) => {
      const { options, resolve } = dialogs.at(-1);
      const fields = { '[name="url"]': { value: values.url ?? (/name="url"[^>]* value="([^"]*)"/.exec(options.contentHtml)?.[1] || '') },
        '[name="text"]': { value: values.text ?? '' }, '[data-album-paste-why]': { textContent: '' } };
      const told = { queries: 0, answers: 0 };
      const content = { querySelector: (selector) => { told.queries += 1; return fields[selector]; }, addEventListener: (name, run) => { told[name] = run; } };
      options.onMount?.(content, { setSubmitEnabled: (value) => { told.enabled = value; told.answers += 1; } });
      return { enabled: told.enabled, why: fields['[data-album-paste-why]'].textContent, told, fields,
        apply: async () => { resolve(await options.onSubmit(content)); await settled(); },
        refused: async () => options.onSubmit(content).then(() => '', (error) => error.message),
        close: async () => { resolve(null); await settled(); } };
    },
    shown: () => text(page.html),
    // ``kind``: the field written in, by default the one the value is for.
    type: (value, kind = value === RELEASE || value.includes('musicbrainz.org') ? 'musicbrainz-album' : 'web-page') => context.handleMusicBrainzArtistProblemEvent({ type: 'input',
      target: { value, closest: (selector) => (selector === '[data-album-link]' ? panel : fields[kind]), matches: (selector) => selector === '[data-album-link-value]' } }),
    connect: async (kind = 'web-page') => {
      const button = fields[kind]['[data-detail-link-connect]'];
      const handled = context.handleMusicBrainzArtistProblemEvent({ type: 'click', preventDefault() {},
        target: { closest: (selector) => (selector === '[data-album-link]' ? panel : selector === '[data-detail-link-connect]' ? button : null) } });
      await settled();
      return handled;
    },
    press: async (name, index = name === 'album-link-confirm' ? 'web-page' : 0) => {
      const handled = context.handleMusicBrainzArtistProblemEvent({ type: 'click', preventDefault() {},
        target: { closest: (selector) => (selector === '[data-album-link]' ? panel : selector === `[data-${name}]` ? { dataset: { [camel(name)]: String(index) } } : null) } });
      await settled();
      return handled;
    },
    tick: async () => { timers.shift().run(); await settled(); },
  };
}

test('the three fields stand in the panel of every album, under its connected resources, each under its badge', () => {
  const panel = open(NONE);
  assert.match(panel.shown(), /^Connected Resources No connected resources yet\. MusicBrainz release group or release Connect Discogs release Connect Another web page Connect Paste raw info Where the app finds no track list on a page, Claude reads it\./);
  assert.match(panel.page.html, /class="search-field-control ui-input-action">\s*<input id="problematic-album-musicbrainz-album" type="search"/);
  assert.deepEqual([...panel.page.html.matchAll(/__name"><span class="ui-external-link--(\w+)"/g)].map(([, service]) => service), ['musicbrainz', 'discogs', 'website']);
  assert.equal(panel.page.html.match(/<button[^>]*(disabled[^>]*data-detail-link-connect|data-detail-link-connect[^>]*disabled)/g).length, 3);
  assert.match(open(undefined).shown(), /^Connected Resources No connected resources yet\./, 'an album with a certain match too');
  assert.doesNotMatch(open(NONE, { item: { musicbrainz_album_key: '' } }).page.html, /data-album-link/);
  assert.equal(panel.requests.length, 0);
});

test('the resources an opened album reads are drawn in its panel alone', async () => {
  const panel = open(NONE, { item: { musicbrainz_resources: undefined }, answers: { [`GET ${PAGE}`]: CONNECTED } });
  const drawn = panel.page.html;
  await panel.settled();
  const [[before, after]] = panel.page.kept;
  assert.ok(drawn.includes(before) && after === panel.page.html, 'the shown detail is known to hold the new panel');
  assert.deepEqual([panel.page.renders, panel.page.panels, panel.requests.length], [1, 1, 1]);
  assert.match(panel.shown(), /^Connected Resources Resource How it got here Actions Amber Cedar lanterns\.example Added by you/);
});

test('the resources of an album Discogs lacks draw its whole detail: its Apply rests on what is connected', async () => {
  const panel = open(NONE, { item: { musicbrainz_resources: undefined }, answers: { [`GET ${PAGE}`]: CONNECTED } });
  const [{ url }] = CONNECTED.resources;
  panel.album.discogs_lacks = {};
  panel.context.buildDiscogsLacksHtml = ({ musicbrainz_resources: resources }) => `<p>${resources?.some((resource) => resource.url === url) ? 'is connected' : 'may apply'}</p>`;
  await panel.settled();
  assert.deepEqual([panel.page.renders, panel.page.panels, panel.requests.length], [2, 0, 1]);
  assert.match(panel.shown(), /^is connected Connected Resources Resource/);
});

test('a detail whose panel was drawn anew is not drawn again by the next render of the same entry', () => {
  const source = fs.readFileSync(path.join(repoRoot, 'music_app/static/js/runtime/utility-renderers-and-actions.js'), 'utf8');
  const context = {};
  vm.runInNewContext(`${source.slice(0, source.indexOf('function disposeProblematicFilesVirtualList'))}
    this.show = showProblematicDetail; this.keep = keepProblematicDetailShown;`, context);
  let draws = 0;
  const pane = { firstElementChild: null, set innerHTML(_html) { draws += 1; this.firstElementChild = {}; } };
  context.show(pane, 'k1', '<h3>Amber</h3><p>reading</p>');
  context.keep(pane, 'reading', 'costs $& more');
  context.show(pane, 'k1', '<h3>Amber</h3><p>costs $& more</p>');
  assert.equal(draws, 1);
  context.show(pane, 'k1', '<h3>Amber</h3><p>other</p>');
  assert.equal(draws, 2, 'anything else that changed is drawn');
});

test('a pasted address has the badge that opens it at the right of its field', () => {
  const panel = open(NONE);
  const badge = (kind) => panel.fields[kind]['[data-detail-link-open]'].innerHTML;
  panel.type(URL_GIVEN);
  assert.match(badge('web-page'), new RegExp(`^<a class="ui-external-link ui-external-link--website[^>]*href="${URL_GIVEN}" target="_blank"`));
  panel.type(`https://musicbrainz.org/release/${RELEASE}`);
  assert.match(badge('musicbrainz-album'), new RegExp(`^<a class="ui-external-link ui-external-link--musicbrainz[^>]*href="https://musicbrainz.org/release/${RELEASE}"`));
  assert.equal(panel.requests.length, 0);
});

test('a link of another service is refused where it was pasted, and what stands in the other fields stays', () => {
  const panel = open(NONE);
  panel.type(URL_GIVEN);
  panel.type('https://www.discogs.com/release/4411', 'musicbrainz-album');
  assert.equal(panel.fields['musicbrainz-album']['[data-detail-link-helper]'].textContent, 'This is a Discogs link. Paste it in the Discogs field.');
  assert.equal(panel.fields['musicbrainz-album']['[data-detail-link-connect]'].disabled, true);
  panel.context.renderProblematicFiles();
  assert.match(panel.page.html, /id="problematic-album-musicbrainz-album"[^>]* value="https:\/\/www\.discogs\.com\/release\/4411"/);
  assert.match(panel.page.html, /id="problematic-album-web-page"[^>]* value="https:\/\/lanterns\.example\/amber"/);
  assert.match(panel.shown(), /This is a Discogs link\. Paste it in the Discogs field\./);
});

test('a Discogs release is connected from its own field, and one that does not exist cannot be kept as a link', async () => {
  const url = 'https://www.discogs.com/release/4411';
  const panel = open(NONE, { answers: { [`PUT ${PAGE}`]: { status: 'saved' }, [`GET ${PAGE}`]: { ...NONE, resources: [resource({ url, reference: url, site: 'Discogs' })] } } });
  panel.type(`${url}-Amber-Cedar`, 'discogs-release');
  await panel.connect('discogs-release');
  assert.deepEqual(panel.requests[0], [`PUT ${PAGE}`, { album_key: 'k1', url }]);
  assert.match(panel.shown(), /Amber Cedar Discogs Added by you/);

  const gone = open(NONE, { answers: { [`PUT ${PAGE}`]: new Error('Discogs has no such release.') } });
  gone.type(url, 'discogs-release');
  await gone.connect('discogs-release');
  assert.match(gone.shown(), /Discogs release Connect Discogs has no such release\. Another web page/);
  assert.doesNotMatch(gone.shown(), /Keep as a link/);
});

test('typing changes the field alone, and Connect takes a page or a release only', () => {
  const panel = open(NONE);
  const renders = panel.page.renders;
  for (const [value, off, kind] of [['lanterns', true], [URL_GIVEN, false], [RELEASE, false, 'musicbrainz-album'], ['', true], ['file:///c', true]]) {
    assert.equal(panel.type(value, kind), true);
    assert.equal(panel.fields[kind || 'web-page']['[data-detail-link-connect]'].disabled, off, value);
  }
  assert.equal(panel.page.renders, renders);
  assert.equal(panel.requests.length, 0);
});

test('a page our own reader connects shows its link with the button that takes it off, and ends the note', async () => {
  const note = { verdict: 'not_sure', reason: 'Two songs are missing.', pages: [], related: [], replacements: [] };
  const panel = open(NONE, { item: { musicbrainz_research: note }, answers: { [`PUT ${PAGE}`]: { status: 'saved' }, [`GET ${PAGE}`]: [CONNECTED, NONE] } });
  assert.match(panel.shown(), /Two songs are missing/);
  panel.type(URL_GIVEN);
  const pressed = panel.connect();
  assert.match(panel.shown(), /Reading the page…/);
  assert.match(panel.page.html, /aria-busy="true"/);
  assert.equal(await pressed, true);

  assert.deepEqual(panel.requests, [[`PUT ${PAGE}`, { album_key: 'k1', url: URL_GIVEN }], [`GET ${PAGE}`, 'album_key=k1']]);
  assert.match(panel.shown(), /^Connected Resources Resource How it got here Actions Amber Cedar lanterns\.example Added by you/);
  assert.match(panel.page.html, /aria-label="Remove Amber Cedar"[^>]*data-album-resource-remove="0"|data-album-resource-remove="0"[^>]*aria-label="Remove Amber Cedar"/);
  assert.doesNotMatch(panel.shown(), /Two songs are missing/);
  assert.match(panel.toasts[0][1], /^Connected to lanterns\.example\. What it corrects follows in the Edits Queue\.$/);
  await panel.press('album-resource-remove');
  assert.deepEqual([panel.dialogs[0].options.title, panel.dialogs[0].options.acceptLabel], ['Remove this page?', 'Remove']);
  assert.deepEqual(panel.requests[2], [`PUT ${PAGE}`, { album_key: 'k1', refuse: URL_GIVEN }]);
  assert.match(panel.shown(), /No connected resources yet\./);
});

test('fewer than half of the songs are shown with what fits, and connect only once confirmed', async () => {
  const few = { ...NONE, state: 'few_fit', url: URL_GIVEN, site: 'lanterns.example', fit: FIT };
  const panel = open(NONE, { answers: { [`PUT ${PAGE}`]: { status: 'few_fit', fit: FIT }, [`GET ${PAGE}`]: [few, CONNECTED] } });
  panel.type(URL_GIVEN);
  await panel.connect();
  assert.match(panel.shown(), /Fewer than half of this album's songs are on this page\./);
  assert.match(panel.shown(), /Your page Evidence Actions Amber Cedar The Lantern Choir · lanterns\.example · .*3 titles not on it .*Evidence 1 of 4 lengths .*Connect anyway/);
  await panel.press('album-link-confirm');
  assert.deepEqual(panel.requests[2], [`PUT ${PAGE}`, { album_key: 'k1', url: URL_GIVEN, confirmed: true }]);
  assert.match(panel.shown(), /Added by you/);

  // Another address typed since is another question.
  const stored = open(few);
  stored.type('https://lanterns.example/other');
  await stored.press('album-link-confirm');
  assert.deepEqual(stored.requests[0], [`PUT ${PAGE}`, { album_key: 'k1', url: 'https://lanterns.example/other' }], 'not confirmed yet');
});

test('while Claude reads the page the panel stays busy and shows the answer when it is there', async () => {
  const asking = { ...NONE, state: 'asking', url: URL_GIVEN, site: 'lanterns.example' };
  const failed = { ...asking, state: 'failed', message: 'Claude found no track list on this page.' };
  const panel = open(asking, { answers: { [`GET ${PAGE}`]: [asking, failed] } });
  assert.match(panel.shown(), /Claude is reading this page\. You can go on working; the answer is shown here\./);
  assert.match(open({ ...asking, pasted: true }, { answers: { [`GET ${PAGE}`]: [asking] } }).shown(), /Claude is reading the pasted text\./);
  assert.match(panel.page.html, /aria-busy="true"/);
  panel.context.renderProblematicFiles();
  assert.equal(panel.timers.length, 1, 'one wait however often it is drawn');
  await panel.tick();
  assert.equal(panel.timers.length, 1);
  await panel.tick();

  assert.equal(panel.timers.length, 0);
  assert.match(panel.page.html, /musicbrainz-manual-helper is-error/);
  assert.match(panel.shown(), /Claude found no track list on this page\. Keep as a link/);
});

test('another address can be given while Claude reads, and stays when the answer comes', async () => {
  const asking = { ...NONE, state: 'asking', url: URL_GIVEN };
  const panel = open(asking, { answers: { [`GET ${PAGE}`]: { ...asking, state: 'failed', message: 'No list.' } } });
  assert.doesNotMatch(panel.page.html, /<input[^>]* disabled/);
  panel.type('https://lanterns.example/other');
  assert.equal(panel.fields['web-page']['[data-detail-link-connect]'].disabled, false);
  await panel.tick();
  assert.match(panel.page.html, /value="https:\/\/lanterns\.example\/other"/);
  assert.doesNotMatch(panel.shown(), /No list/);
});

test('nobody asks on for a panel that is no longer open', async () => {
  const panel = open({ ...NONE, state: 'asking', url: URL_GIVEN });
  panel.page.html = '';
  await panel.tick();
  assert.deepEqual([panel.timers.length, panel.requests.length], [0, 0]);

  const closed = open({ ...NONE, state: 'asking', url: URL_GIVEN });
  closed.page.overlay = { hidden: true };  // Problematic Files was closed: its detail is still in the page.
  await closed.tick();
  assert.deepEqual([closed.timers.length, closed.requests.length], [0, 0]);
});

test('a release goes the way MusicBrainz Info goes, and one with other tracks is confirmed first', async () => {
  const verified = { status: 'ok', tracklist: { agrees: false, local_count: 4, remote_count: 9 }, artist_line: { case: 'belongs' } };
  const panel = open(NONE, { answers: { [`POST ${IDENTITY}/verify`]: verified, [`GET ${IDENTITY}`]: { revision: 'r1' }, [`PUT ${IDENTITY}`]: { status: 'saved' } } });
  panel.type(RELEASE);
  await panel.connect('musicbrainz-album');
  assert.match(panel.shown(), /This album has 4 tracks; the release lists 9\. Connect anyway/);
  assert.equal(panel.requests.length, 1);
  await panel.press('album-link-confirm', 'musicbrainz-album');
  assert.deepEqual(panel.requests.at(-1), [`PUT ${IDENTITY}`, { album_key: 'k1', revision: 'r1', reference: RELEASE }]);
  assert.match(panel.toasts[0][1], /Connected to this MusicBrainz release/);

  const unknown = open(NONE, { answers: { [`POST ${IDENTITY}/verify`]: { status: 'not_found' } } });
  unknown.type(RELEASE);
  await unknown.connect('musicbrainz-album');
  assert.match(unknown.shown(), /MusicBrainz has no release group or release with that ID\./);
  assert.doesNotMatch(unknown.shown(), /Keep as a link/);
});

test('a refused request says why and leaves the field usable', async () => {
  const panel = open(NONE, { answers: { [`PUT ${PAGE}`]: new Error('That is not the address of a web page.') } });
  panel.type(URL_GIVEN);
  await panel.connect();
  assert.match(panel.shown(), /That is not the address of a web page\./);
  assert.doesNotMatch(panel.page.html, /aria-busy/);
});

test('every connected source has a row with its badge, how it got there and, for the tag source, the checkmark', () => {
  const panel = open(NONE, { item: { musicbrainz_resources: THREE } });
  assert.match(panel.shown(), /Amber Cedar MusicBrainz Found by the app .*Amber Cedar Discogs Found by the app .*Amber Cedar lanterns\.example Pasted by you/);
  assert.equal(panel.page.html.match(/ui-icon--chosen/g).length, 1, 'one tag source');
  assert.match(panel.page.html, /data-album-resource="0"[^>]*aria-selected="true"/);
  assert.match(panel.page.html, /aria-label="Tags come from this resource" title="Tags come from this resource, chosen by the app"/);
  assert.equal(panel.page.html.match(/class="album-resource__icon"/g).length, 3, 'the badge of each site');
  assert.equal(panel.page.html.match(/data-album-resource-open="\d"/g).length, 3, 'one button opens each page');
  assert.doesNotMatch(panel.page.html, /<a [^>]*href="https:\/\/www\.discogs\.com/, 'and nothing else in the row does');
  assert.deepEqual(panel.page.html.match(/data-album-resource-remove="\d"/g), ['data-album-resource-remove="2"'], 'only what the owner added');
  assert.deepEqual(panel.page.html.match(/data-album-resource-use="\d"/g), ['data-album-resource-use="1"', 'data-album-resource-use="2"']);
  assert.equal(panel.requests.length, 0);
});

test('the resources of an opened album are read once, and an album that cannot be read says so instead of "none"', async () => {
  const panel = open(undefined, { item: { musicbrainz_resources: undefined }, answers: { [`GET ${PAGE}`]: { ...NONE, resources: THREE } } });
  assert.match(panel.shown(), /^Connected Resources Loading…/);
  panel.context.renderProblematicFiles();
  await panel.settled();
  assert.deepEqual(panel.requests, [[`GET ${PAGE}`, 'album_key=k1']]);
  assert.match(panel.shown(), /Amber Cedar Discogs Found by the app/);

  const lost = open(undefined, { item: { musicbrainz_resources: undefined }, answers: { [`GET ${PAGE}`]: new Error('gone') } });
  await lost.settled();
  assert.match(lost.shown(), /The connected resources could not be read\./);
  assert.doesNotMatch(lost.shown(), /No connected resources yet/);
  lost.context.renderProblematicFiles();
  assert.equal(lost.requests.length, 1, 'not again at once');
});

test('an account that may not connect anything is shown no panel', async () => {
  const refused = open(undefined, { item: { musicbrainz_resources: undefined }, allows: () => false });
  await refused.settled();
  assert.equal(refused.shown(), '');
  assert.doesNotMatch(refused.page.html, /data-album-link|Connected Resources|Paste raw info/);
  assert.equal(refused.requests.length, 0, 'nothing is asked that would be refused');
});

test('"Paste raw info" needs the page the text is from, and connects what was pasted', async () => {
  const pasted = { ...NONE, resources: [resource({ how: 'pasted by you' })] };
  const panel = open(NONE, { answers: { [`POST ${PAGE}/paste`]: { status: 'saved' }, [`GET ${PAGE}`]: pasted } });
  panel.type(URL_GIVEN);
  await panel.press('album-link-paste');
  const { options } = panel.dialogs[0];
  assert.deepEqual([options.title, options.submitLabel, options.submitEnabled], ['Paste raw info', 'Apply', false]);
  assert.match(options.contentHtml, /class="app-form-field"><span>Page this text is from<\/span><input type="url" name="url"[^>]* value="https:\/\/lanterns\.example\/amber"/);
  assert.match(options.contentHtml, /<textarea name="text"/);
  assert.match(text(options.contentHtml), /You can paste a track list, the page's text or the page's source\./);

  const unnamed = panel.form({ url: '', text: '1. Amber 3:10' });
  assert.deepEqual([unnamed.enabled, unnamed.why], [false, 'Give the address of the page this text is from, so the app knows its source.']);
  assert.equal(panel.form({ url: 'lanterns', text: '1. Amber 3:10' }).enabled, false);
  assert.deepEqual([panel.form({ text: '  ' }).enabled, panel.form({ text: '  ' }).why], [false, '']);
  const form = panel.form({ text: '1. Amber 3:10' });
  assert.deepEqual([form.enabled, form.why], [true, '']);
  await form.apply();

  assert.deepEqual(panel.requests, [[`POST ${PAGE}/paste`, { album_key: 'k1', url: URL_GIVEN, text: '1. Amber 3:10' }], [`GET ${PAGE}`, 'album_key=k1']]);
  assert.match(panel.shown(), /Amber Cedar lanterns\.example Pasted by you/);
  assert.match(panel.toasts[0][1], /^Connected to lanterns\.example\./);
});

test('a paste without a track list says what was taken, and one the server refuses says why in the form', async () => {
  const kept = open(NONE, { answers: { [`POST ${PAGE}/paste`]: { status: 'saved', message: 'Lineup and label saved.' },
    [`GET ${PAGE}`]: { ...NONE, resources: [resource({ how: 'pasted by you', has_tracks: false })] } } });
  await kept.press('album-link-paste');
  await kept.form({ url: URL_GIVEN, text: 'Label: Cedar Works' }).apply();
  assert.match(kept.shown(), /Pasted by you .*Lineup and label saved\./);
  assert.equal(kept.toasts.length, 0);

  const none = open(NONE, { answers: { [`POST ${PAGE}/paste`]: { status: 'failed', message: 'No track list found in this text.' } } });
  await none.press('album-link-paste');
  assert.equal(await none.form({ url: URL_GIVEN, text: 'hello' }).refused(), 'No track list found in this text.');
  assert.equal(none.requests.length, 1, 'nothing is read anew');

  const closed = open(NONE);
  await closed.press('album-link-paste');
  await closed.form().close();
  assert.equal(closed.requests.length, 0);
});

test('a paste with fewer than half of the songs is shown with what differs and connects once confirmed', async () => {
  const panel = open(NONE, { answers: { [`POST ${PAGE}/paste`]: [{ status: 'few_fit', fit: FIT }, { status: 'saved' }], [`GET ${PAGE}`]: CONNECTED } });
  await panel.press('album-link-paste');
  await panel.form({ url: URL_GIVEN, text: '1. Amber 3:10' }).apply();
  assert.match(panel.dialogs[1].options.message, /^Fewer than half of this album's songs are on this page: 1 of 4 songs with your length\. 3 titles not on it\. 3 other titles on it\.$/);
  assert.deepEqual(panel.requests[1], [`POST ${PAGE}/paste`, { album_key: 'k1', url: URL_GIVEN, text: '1. Amber 3:10', confirmed: true }]);
});

test('another resource becomes the tag source once "Sync up with this resource?" is answered with Yes', async () => {
  const after = THREE.map((row, index) => ({ ...row, tag_source: index === 1, tag_source_by: index === 1 ? 'you' : null }));
  const panel = open(NONE, { item: { musicbrainz_resources: THREE }, answers: { [`GET ${PAGE}/tag-source`]: { can: true, reason: null, fit: { ...FIT, same: 4 } },
    [`PUT ${PAGE}/tag-source`]: { status: 'saved', approved: 3 }, [`GET ${PAGE}`]: { ...NONE, resources: after } } });
  await panel.press('album-resource-use', 1);
  assert.deepEqual(panel.requests[0], [`GET ${PAGE}/tag-source`, 'album_key=k1&source=discogs&reference=4411']);
  const { options } = panel.dialogs[0];
  assert.deepEqual([options.title, options.submitLabel, options.cancelLabel, options.mode], ['Sync up with this resource?', 'Yes', 'No', undefined]);
  assert.equal(text(options.contentHtml), 'Amber Cedar', 'a full match has nothing to say');
  await panel.form().apply();
  assert.deepEqual(panel.requests[1], [`PUT ${PAGE}/tag-source`, { album_key: 'k1', source: 'discogs', reference: '4411' }]);
  assert.match(panel.page.html, /data-album-resource="1"[^>]*aria-selected="true"/);
  assert.match(panel.page.html, /chosen by you"/);
  assert.match(panel.toasts[0][1], /^Tags now come from Discogs\. Each change can be undone in the Edits Queue\.$/);
});

test('a resource that does not fully match lists the differences, No changes nothing, and a plain link cannot be chosen', async () => {
  const apart = { ...FIT, same: 2, apart: [{ title: 'Amber', seconds: 9 }], apart_count: 1 };
  const panel = open(NONE, { item: { musicbrainz_resources: THREE }, answers: { [`GET ${PAGE}/tag-source`]: { can: true, reason: null, fit: apart } } });
  await panel.press('album-resource-use', 2);
  assert.match(text(panel.dialogs[0].options.contentHtml),
    /^Amber Cedar The release on this resource does not fully match because: “Amber” differs by 0:09 1 title not on it 1 other title on it$/);
  await panel.form().close();
  assert.equal(panel.requests.length, 1);
  assert.match(panel.page.html, /data-album-resource="0"[^>]*aria-selected="true"/);

  const link = open(NONE, { item: { musicbrainz_resources: THREE }, answers: { [`GET ${PAGE}/tag-source`]: { can: false, reason: 'This resource has no track list, so tags cannot come from it.', fit: null } } });
  await link.press('album-resource-use', 2);
  assert.equal(link.dialogs[0].options.mode, 'reading', 'only the close button');
  assert.match(text(link.dialogs[0].options.contentHtml), /^Amber Cedar This resource has no track list, so tags cannot come from it\.$/);
});

test('a long press on a row asks the same question, and a short touch, a button or the tag source itself does not', async () => {
  const panel = open(NONE, { item: { musicbrainz_resources: THREE }, answers: { [`GET ${PAGE}/tag-source`]: { can: true, reason: null, fit: FIT } } });
  const touch = (index, { pointerType = 'touch', button = false } = {}) => panel.held.pointerdown({ pointerType,
    target: { closest: (selector) => (selector === 'button' ? (button ? {} : null) : { dataset: { albumResource: String(index) } }) } });
  touch(1);
  assert.equal(panel.timers.at(-1).delay, 500);
  panel.held.pointerup();
  touch(0);
  touch(1, { pointerType: 'mouse' });
  touch(1, { button: true });
  assert.equal(panel.timers.length, 0, 'a lifted finger, the tag source, a mouse and a button ask nothing');
  touch(2);
  await panel.tick();
  assert.deepEqual(panel.requests, [[`GET ${PAGE}/tag-source`, `album_key=k1&source=web&reference=${encodeURIComponent(URL_GIVEN)}`]]);
  assert.equal(panel.dialogs[0].options.title, 'Sync up with this resource?');
});

test('bounded interaction: a poll for an answer about a page reads its album once and keeps one timer', async () => {
  const poll = async (albums) => {
    const asking = { ...NONE, state: 'asking', url: URL_GIVEN };
    const panel = open(asking, { answers: { [`GET ${PAGE}`]: asking } });
    for (let number = 0; number < albums; number += 1) panel.context.state.utility.problematicFiles.push({ key: `other-${number}` });
    const counter = createInteractionCounter();
    return counter.measure(async () => {
      const before = [panel.requests.length, panel.page.renders];
      await panel.tick();
      counter.count('requests', panel.requests.length - before[0]);
      counter.count('renderCommits', panel.page.renders - before[1]);
      counter.count('timers', panel.timers.length);
    });
  };
  const { small, large } = await measureScalePair({ id: 'js:runtime/album-page-link.js#waitForAlbumPage', small: 1, large: 5000, run: poll,
    budgets: { requests: 1, timers: 1, renderCommits: 0 }, growth: { metric: 'requests', largeMinusSmallMax: 0 } });
  assert.deepEqual(large, small);
});

test('bounded interaction: a keystroke in "Paste raw info" reads its own three fields, however long the text or the list', async () => {
  const keystroke = async (albums) => {
    const panel = open(NONE);
    for (let number = 0; number < albums; number += 1) panel.context.state.utility.problematicFiles.push({ key: `other-${number}` });
    await panel.press('album-link-paste');
    const form = panel.form({ url: URL_GIVEN, text: '1. Amber 3:10\n'.repeat(albums) });
    const counter = createInteractionCounter();
    return counter.measure(async () => {
      const before = [form.told.queries, form.told.answers, panel.requests.length, panel.page.renders];
      form.told.input();
      counter.count('domQueries', form.told.queries - before[0]);
      counter.count('outputEmissions', form.told.answers - before[1]);
      counter.count('requests', panel.requests.length - before[2]);
      counter.count('renderCommits', panel.page.renders - before[3]);
    });
  };
  const { small, large } = await measureScalePair({ id: 'js:runtime/album-page-link.js#pasteAlbumInfo', small: 1, large: 5000, run: keystroke,
    budgets: { domQueries: 3, outputEmissions: 1, requests: 0, renderCommits: 0 }, growth: { metric: 'domQueries', largeMinusSmallMax: 0 } });
  assert.deepEqual(large, small);
});

test('bounded interaction: a long press on a resource asks about that one resource, however many albums are listed', async () => {
  const hold = async (albums) => {
    const panel = open(NONE, { item: { musicbrainz_resources: THREE }, answers: { [`GET ${PAGE}/tag-source`]: { can: true, reason: null, fit: FIT } } });
    for (let number = 0; number < albums; number += 1) panel.context.state.utility.problematicFiles.push({ key: `other-${number}` });
    const counter = createInteractionCounter();
    return counter.measure(async () => {
      const before = [panel.requests.length, panel.page.renders];
      panel.held.pointerdown({ pointerType: 'touch', target: { closest: (selector) => (selector === 'button' ? null : { dataset: { albumResource: '1' } }) } });
      counter.count('timers', panel.timers.length);
      await panel.tick();
      panel.held.pointerup();
      counter.count('requests', panel.requests.length - before[0]);
      counter.count('renderCommits', panel.page.renders - before[1]);
      counter.count('outputEmissions', panel.dialogs.length);
    });
  };
  const { small, large } = await measureScalePair({ id: 'js:runtime/album-page-link.js#bindAlbumResourceHold', small: 1, large: 5000, run: hold,
    budgets: { timers: 1, requests: 1, renderCommits: 0, outputEmissions: 1 }, growth: { metric: 'requests', largeMinusSmallMax: 0 } });
  assert.deepEqual(large, small);
});
