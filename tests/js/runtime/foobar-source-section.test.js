const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { measureInteractionContract } = require('../helpers/request-capture');

const runtime = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');

const settle = () => new Promise(resolve => setImmediate(resolve));

function load(status, owner = {}, overrides = {}) {
  const context = {
    state: { utility: { foobarSource: { status, ...owner } } },
    escapeHtml: value => String(value ?? '').replace(/[&<>"]/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[character])),
    Intl, btoa, clearTimeout, setTimeout: () => 0, document: { querySelector: () => null }, ...overrides,
  };
  context.window = context;
  vm.createContext(context);
  for (const name of ['../path-input.js', '../button-component.js', 'gallery-main-components.js', 'utility-list-builders.js', 'album-track-table.js', 'foobar-source.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, name), 'utf8'), context);
  }
  return context;
}

const PREVIEW = { songs: 1200, matched: 1100, foobar_plays: 5000, undated: 2000, shared: 900, only_foobar: 4100, rated: 70, corrected: 12 };
const DATABASE = { name: 'metadb.sqlite', location: 'D:\\foobar\\metadb.sqlite', uploaded: false };
const READY = { phase: 'ready', imported: true, can_manage: true, can_sync: true, can_write_back: true, database: DATABASE, preview: PREVIEW };
const page = (status, owner) => load({ can_manage: true, ...status }, owner).buildFoobarSourceSection();
const numbers = html => Object.fromEntries([...html.matchAll(/<dt>([^<]+)(?:<small>[^<]*<\/small>)?<\/dt><dd>(?:<button[\s\S]*?<\/button>)?<span>([^<]+)</g)].map(match => [match[1], match[2]]));

test('the page asks for a database file and, apart from it, a playback statistics file', () => {
  const html = page({ phase: 'not_chosen' });
  for (const role of ['database', 'statistics']) {
    assert.match(html, new RegExp(`data-foobar-source-field="${role}"`));
    assert.match(html, new RegExp(`<input type="file" hidden data-foobar-source-file="${role}"`));
  }
  assert.match(html, /data-foobar-source-field="zone"/);
  // A chosen file is read at once: there is no button for it.
  assert.doesNotMatch(html, />Read</);
});

test('someone who may not manage the source can read the page but not act', () => {
  const html = page({ phase: 'not_chosen', can_manage: false });
  assert.match(html, /<input[^>]* disabled[^>]* data-foobar-source-field="database"/);
});

test('while it reads, the fields stay and the running step says how far it is', () => {
  const html = page({ phase: 'reading', reading: true, database: DATABASE, statistics: { name: 'a.xml' }, progress: { step: 'database', processed: 35000, total: 64121 } });
  assert.match(html, /value="D:\\foobar\\metadb\.sqlite"/);
  assert.match(html, /data-step-state="done"[\s\S]*Reading playback statistics[\s\S]*data-step-state="now"[\s\S]*Reading the database[\s\S]*35,000 of 64,121 records/);
  assert.match(html, /aria-valuenow="55"/);
  assert.ok(html.indexOf('data-foobar-source-progress') < html.indexOf('data-foobar-source-sync'));
});

test('the preview adds up and nothing is imported before Import', () => {
  const html = page({ phase: 'preview', imported: false, database: DATABASE, preview: PREVIEW });
  assert.match(html, /Nothing has changed in Album Haven yet/);
  assert.deepEqual(numbers(html), {
    'With a date and time': '3,000', 'Only counted': '2,000', 'Already in your play counts': '-900', 'New plays to add': '4,100',
    'In your library': '1,100', 'Not found in your library': '100', All: '1,200', 'Songs with stars': '70' });
  assert.match(html, /stored 12 winter play times one hour early/);
  assert.match(html, /data-foobar-source-import/);
  assert.match(html, /data-foobar-missing/);
});

test('Sync is always on the page, and works once foobar2000 is imported', () => {
  assert.match(page({ phase: 'not_chosen' }), /Available once foobar2000 is imported/);
  let html = page({ ...READY, sync_enabled: false });
  assert.match(html, /id="foobar-source-sync"[^>]*aria-checked="false"/);
  assert.match(html, /<input type="checkbox" disabled data-foobar-source-backward>/);
  html = page({ ...READY, sync_enabled: true, write_back_enabled: true, write_back_waiting: 3 });
  assert.match(html, /<input type="checkbox" checked data-foobar-source-backward>/);
  assert.match(html, /3 plays are waiting for foobar2000 to close/);
  assert.match(html, /yours stay/);
  html = page({ ...READY, sync_enabled: true, write_back_error: 'Turned off: <unknown layout>.' });
  assert.match(html, /data-foobar-backward-error>Turned off: &lt;unknown layout&gt;\.</);
});

test('a file from another computer says it is read once, and offers no sync', () => {
  const html = page({ ...READY, can_sync: false, can_write_back: false, database: { name: 'metadb.sqlite', uploaded: true } });
  assert.match(html, /is sent there and read once/);
  assert.match(html, /its changes cannot be seen from here/);
  assert.match(html, /id="foobar-source-sync"[^>]*disabled/);
});

test('a read error is shown and can be started over', () => {
  const html = page({ phase: 'failed', database: DATABASE, preview: {}, error: 'This is <not> a database.' });
  assert.match(html, /data-foobar-source-failure>This is &lt;not&gt; a database\./);
  assert.match(html, /Start over/);
});

function chosenFile(name, text) {
  const bytes = Buffer.from(text);
  return { name, size: bytes.length, slice: (start, end) => ({ part: bytes.subarray(start, end).toString(), arrayBuffer: async () => Uint8Array.from(bytes.subarray(start, end)).buffer }) };
}

function server(answers) {
  const requests = [];
  return { requests, fetch: async (url, options = {}) => {
    requests.push([options.method || 'GET', url, typeof options.body === 'string' ? JSON.parse(options.body) : options.body?.part]);
    const found = Object.entries(answers).find(([part]) => url.includes(part))?.[1] || { ok: true };
    return { ok: found.ok !== false, json: async () => found };
  } };
}

test('bounded interaction: a finished foobar2000 page asks once however many songs it holds, and a closed one never', async () => {
  await measureInteractionContract('js:runtime/foobar-source.js#loadFoobarSource', {
    setup: (songs) => {
      const requests = [];
      const page_ = { open: true, requests, timers: 0 };
      page_.context = load(null, {}, {
        fetch: async (url) => { requests.push(url); return { ok: true, json: async () => ({ ok: true, ...READY, preview: { ...PREVIEW, songs } }) }; },
        setTimeout: () => { page_.timers += 1; return 1; },
        document: { querySelector: () => (page_.open ? { offsetParent: {}, querySelector: () => null } : null) },
      });
      return page_;
    },
    async act(page_) {
      await page_.context.loadFoobarSource();
      assert.equal(page_.timers, 0, 'a finished import is not followed');
      return { requests: page_.requests.splice(0) };
    },
    async unrelatedChange(page_) {
      page_.open = false;
      await page_.context.loadFoobarSource();
      return { requests: page_.requests.splice(0) };
    },
  });
});

test('a chosen file this computer has is read from its place, without another press', async () => {
  const { requests, fetch } = server({ '/locate': { ok: true, location: 'D:\\foobar\\metadb.sqlite' } });
  const context = load({ phase: 'not_chosen', can_manage: true }, {}, { fetch, document: { querySelector: () => ({ querySelector: () => null }) } });
  await context.chooseFoobarFiles('database', [chosenFile('metadb.sqlite', 'song data')]);
  await settle();
  assert.deepEqual(requests.map(([method, url]) => `${method} ${url.split('/foobar/')[1]}`), ['POST source/locate', 'POST source']);
  assert.equal(requests[1][2].database, 'D:\\foobar\\metadb.sqlite');
  assert.deepEqual([...requests[1][2].uploads], []);
});

test('a sent file is read also when its page is left, and the second database sent before stays', async () => {
  const { requests, fetch } = server({ '/locate': { ok: true, location: '' } });
  let open = true;
  const context = load({ phase: 'preview', can_manage: true, kind: 'folder', database: { name: 'metadb.sqlite', uploaded: true } }, {},
    { fetch: (url, options) => { if (url.includes('/upload')) open = false; return fetch(url, options); },
      document: { querySelector: () => (open ? { querySelector: () => null } : null) } });
  await context.chooseFoobarFiles('statistics', [chosenFile('my stats.xml', 'song data')]);
  assert.deepEqual([...requests.at(-1)[2].uploads], ['my stats.xml', 'metadb.sqlite', 'customdb_sqlite.db']);
});

test('a chosen file this computer does not have is sent and then read', async () => {
  const { requests, fetch } = server({ '/locate': { ok: true, location: '' } });
  const context = load({ phase: 'not_chosen', can_manage: true }, {}, { fetch, document: { querySelector: () => ({ querySelector: () => null }) } });
  await context.chooseFoobarFiles('statistics', [chosenFile('my stats.xml', 'song data')]);
  const [, sent, read] = requests;
  assert.deepEqual(sent, ['PUT', '/utilities/integrations/foobar/source/upload?name=my%20stats.xml&offset=0', 'song data']);
  assert.deepEqual([read[2].statistics, [...read[2].uploads]], ['', ['my stats.xml']]);
});

test('a failed upload is said and nothing is read', async () => {
  const { requests, fetch } = server({ '/locate': { ok: true, location: '' }, '/upload': { ok: false, error: 'This file is too large.' } });
  const context = load({ phase: 'not_chosen', can_manage: true }, {}, { fetch });
  await context.chooseFoobarFiles('database', [chosenFile('metadb.sqlite', 'x')]);
  assert.equal(requests.length, 2);
  assert.match(context.buildFoobarSourceSection(), /data-foobar-source-error>This file is too large\./);
});

test('a typed path is read when the field is left, and an unchanged one is not', async () => {
  const { requests, fetch } = server({});
  const context = load({ phase: 'preview', can_manage: true, database: DATABASE, zone: 'UTC' }, {}, { fetch, document: { querySelector: () => ({ querySelector: () => null }) } });
  const field = value => ({ target: { value, getAttribute: () => 'database' } });
  context.handleFoobarSourceInput(field(DATABASE.location));
  context.handleFoobarSourceChange(field(DATABASE.location));
  assert.equal(requests.length, 0);
  context.handleFoobarSourceInput(field('E:\\other\\metadb.sqlite'));
  context.handleFoobarSourceChange(field('E:\\other\\metadb.sqlite'));
  await settle();
  assert.equal(requests[0][2].database, 'E:\\other\\metadb.sqlite');
});

test('a reference file opens in the same window, is copied, and Back returns to the guide', async () => {
  const url = '/utilities/integrations/foobar/assets/preset';
  const copied = [];
  const context = load({}, {}, {
    fetch: async address => ({ ok: true, text: async () => 'a <b>', json: async () => ({ ok: true, sections: [{ title: 'Import', body_markdown: 'x' }], reference_assets: [{ title: 'Preset', description: 'For exports', filename: 'preset.txt', view_url: url }, { title: 'Elsewhere', view_url: 'https://x.test/' }] }), address }),
    navigator: { clipboard: { writeText: async text => { copied.push(text); } } },
    formatUtilityGuideMarkdown: text => `<p>${text}</p>`,
  });
  const button = { classList: { toggle() {} }, disabled: true, querySelector: () => button.label, label: {} };
  const content = { innerHTML: '', querySelector: selector => (selector === '[data-foobar-asset-copy]' ? button : null) };
  context.showAppFormDialog = async (options) => { content.innerHTML = options.contentHtml; options.onMount(content); };
  await context.openUtilityFoobarGuide();
  const guide = content.innerHTML;
  assert.match(guide, /Preset[\s\S]*preset\.txt/);
  assert.doesNotMatch(guide, /Elsewhere|target="_blank"/);
  const press = (selector, element) => content.onclick({ preventDefault() {}, target: { closest: asked => (asked === selector ? element : null) } });
  await press('[data-foobar-asset]', { dataset: { foobarAsset: url } });
  assert.match(content.innerHTML, /<pre[^>]*><code>a &lt;b&gt;<\/code>/);
  assert.equal(button.disabled, false);
  await press('[data-foobar-asset-copy]', button);
  assert.deepEqual([copied, button.label.textContent], [['a <b>'], 'Copied']);
  await press('[data-foobar-asset-back]', {});
  assert.equal(content.innerHTML, guide);
});

test('Problematic Files lists the foobar2000 songs the library does not have, read once when opened', async () => {
  const requests = [];
  let drawn = 0;
  const context = load({}, {}, {
    fetch: async (url) => { requests.push(url); return { ok: true, json: async () => ({ ok: true, songs: [{ title: 'Gone <x>', detail: 'Nobody • Nowhere', plays: 6, rating: 4 }] }) }; },
    buildAlertLabelHtml: ({ message }) => message, buildOnPageAlertHtml: ({ title }) => title,
    buildCompactDataTable: ({ rows }) => rows.map(row => Object.values(row.cells).join('|')).join(''),
    renderProblematicFiles: () => { drawn += 1; },
  });
  const item = { key: 'foobar-missing', entity_kind: 'foobar_missing', name: 'foobar2000 songs not found', song_count: 1, problem_reasons: ['Not in your library'] };
  assert.match(context.buildFoobarMissingDetail(item), /Loading songs/);
  await Promise.all([context.loadFoobarMissingSongs(item), context.loadFoobarMissingSongs(item)]);
  assert.deepEqual([requests, drawn], [['/utilities/integrations/foobar/source/missing'], 1]);
  assert.match(context.buildFoobarMissingDetail(item), /Gone &lt;x&gt;<\/strong><small>Nobody • Nowhere<\/small><\/div>\|6\|4/);
});

test('a love foobar2000 dropped is said on the heart, and the song stays loved', () => {
  const context = load({});
  context.canManagePreferences = () => true;
  vm.runInContext(fs.readFileSync(path.join(runtime, 'ratings-and-love.js'), 'utf8'), context);
  context.canChangeTrackPreference = () => true;
  const heart = context.buildLoveButtonHtml({ identity: 'a', tier: 'loved', foobarTaste: { love_removed: true } });
  assert.match(heart, /data-love-tier="loved"[^>]*title="foobar2000 no longer has this song as loved\. Album Haven keeps your love\./);
  assert.doesNotMatch(context.buildLoveButtonHtml({ identity: 'a', tier: 'loved' }), /foobar2000/);
});

test('the play count hover says what each source counted and what was counted once', () => {
  const { buildTrackPlaysHtml } = load({});
  const html = buildTrackPlaysHtml({ scrobble_count: 14, play_sources: { lastfm: 10, foobar: 9, album_haven: 2, undated: 3, uncertain: 1 } });
  assert.match(html, />14<\/span>/);
  assert.match(html, /Last\.fm: 10 plays\nfoobar2000: 9 plays \(3 without an exact time\)\nAlbum Haven: 2 plays\n7 plays seen by more than one of them, counted once\.\n1 play matched by a looser time, counted once\./);
  assert.equal(buildTrackPlaysHtml({ scrobble_count: 3 }), '<span class="album-track-table__plays">3</span>');
  assert.match(buildTrackPlaysHtml({ scrobble_count: 3, estimated: 1 }), /title="Estimated\.[^"]*">~3</);
  assert.match(buildTrackPlaysHtml({ scrobble_count: 5, play_sources: { lastfm: null, foobar: 5, album_haven: 0, undated: 0, uncertain: 0 } }), /title="foobar2000: 5 plays"/);
});

test('a rating that differs in foobar2000 or in the file tags is said on hover and changes nothing shown', () => {
  const context = load({});
  context.canChangeTrackPreference = () => true;
  context.canManagePreferences = () => true;
  vm.runInContext(fs.readFileSync(path.join(runtime, 'ratings-and-love.js'), 'utf8'), context);
  const song = context.buildTrackRatingHtml({ identity: 'a', value: 5, foobarTaste: { rating: 2, loved: true } });
  assert.match(song, /data-rating-value="5"[^>]*title="foobar2000 rates this song 2 out of 5 and has it as loved\. Album Haven keeps what you set here\."/);
  assert.doesNotMatch(context.buildTrackRatingHtml({ identity: 'a', value: 5 }), / title=/);
  const album = context.buildAlbumRatingHtml({ key: 'k', album_preference: { rating: 6 }, tag_album_rating: 9 });
  assert.match(album, /data-rating-value="6"[^>]*title="The files&#39;? ?tags rate this album 9 out of 10|title="The files' tags rate this album 9 out of 10/);
  assert.doesNotMatch(context.buildAlbumRatingHtml({ key: 'k', album_preference: { rating: 9 }, tag_album_rating: 9 }), / title=/);
  assert.doesNotMatch(context.buildAlbumRatingHtml({ key: 'k', tag_album_rating: 9 }), / title=/);
});
