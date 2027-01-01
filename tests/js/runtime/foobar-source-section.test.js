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
const numbers = html => Object.fromEntries([...html.matchAll(/<dt>([^<]+)(?:<small>[^<]*<\/small>)?<\/dt><dd>(?:<span class="foobar-number__more">[\s\S]*?<\/button><\/span>)?<span>([^<]+)</g)].map(match => [match[1], match[2]]));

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
  // The way to the songs not found is the shared text link, not a button of this page's own.
  assert.match(html, /class="[^"]*ui-text-link"[^>]*data-foobar-missing="1"/);
  // A source that is not imported is ended by Discard alone.
  assert.doesNotMatch(html, /data-foobar-source-disconnect|Remove foobar2000 history/);
});

test('an imported source keeps its path fields open, with the connection removed beside the database path and the history under the statistics file', () => {
  const html = page({ ...READY, statistics: { name: 'a.xml', location: 'D:\\a.xml', uploaded: false } });
  // A path, also a network share as the server sees it, can be typed or chosen again at any time.
  assert.doesNotMatch(html, /<input[^>]* disabled[^>]* data-foobar-source-field="(?:database|statistics)"/);
  assert.doesNotMatch(html, /<button[^>]*data-foobar-source-browse[^>]* disabled/);
  assert.match(html, /placeholder="[^"]*network share/);
  assert.match(html, /data-foobar-source-field="database">[\s\S]*?action-button--destructive[^>]*data-foobar-source-disconnect="1"[^>]*title="Removes foobar connection"/);
  assert.ok(html.indexOf('data-foobar-source-disconnect') < html.indexOf('data-foobar-file="statistics"'));
  assert.match(html, /data-foobar-file="statistics"[\s\S]*ui-button--destructive[^>]*data-foobar-source-remove="1"[\s\S]*Remove foobar2000 history[\s\S]*id="foobar-zone"/);
  assert.equal(html.match(/data-foobar-source-remove/g).length, 1);
  assert.doesNotMatch(html, /Remove import/);
  // With the connection removed the import stays, and only its history can still be removed.
  const disconnected = page({ phase: 'ready', imported: true, can_manage: true, preview: PREVIEW });
  assert.doesNotMatch(disconnected, /data-foobar-source-disconnect/);
  assert.match(disconnected, /Remove foobar2000 history[\s\S]*Added to your play counts/);
});

test('the trash removes only the connection, and the history is removed only once its question is answered with yes', async () => {
  const { requests, fetch } = server({ '/source': { ok: true, ...READY } });
  const asked = [];
  let answer = false;
  const context = load(READY, {}, { fetch, document: { querySelector: () => ({ querySelector: () => null }) },
    showAppConfirmDialog: async (options) => { asked.push(options); return answer; } });
  const press = selector => context.handleFoobarSourceClick({ target: { closest: wanted => (wanted === selector ? {} : null) } });
  await press('[data-foobar-source-disconnect]');
  assert.equal(asked.length, 0);
  assert.deepEqual(requests, [['POST', '/utilities/integrations/foobar/source/remove', { connection_only: true }]]);
  await press('[data-foobar-source-remove]');
  assert.equal(requests.length, 1, 'declined: nothing is removed');
  assert.equal(asked[0].title, 'Remove foobar2000 history?');
  assert.match(asked[0].message, /every play imported from foobar2000[\s\S]*Ratings and loved songs[\s\S]*connection[\s\S]*foobar2000 itself and its files are not touched/);
  assert.deepEqual([asked[0].acceptLabel, asked[0].danger], ['Remove history', true]);
  answer = true;
  await press('[data-foobar-source-remove]');
  assert.deepEqual(requests[1], ['POST', '/utilities/integrations/foobar/source/remove', {}]);
});

test('removing the history shows its steps and how far it is', () => {
  const html = page({ ...READY, phase: 'removing', progress: { step: 'removing_plays', processed: 5000, total: 20000 } });
  assert.match(html, /data-foobar-source-status>Removing foobar history from the library/);
  assert.doesNotMatch(html, /[Tt]aking the import back/);
  assert.match(html, /data-step-state="done"[\s\S]*Counting Last\.fm plays again[\s\S]*data-step-state="now"[\s\S]*Removing foobar2000 plays[\s\S]*5,000 of 20,000 records/);
  assert.match(html, /aria-valuenow="25"/);
  // Nothing is chosen or removed a second time meanwhile.
  assert.match(html, /<input[^>]* disabled[^>]* data-foobar-source-field="database"/);
  assert.match(html, /<button[^>]* data-foobar-source-remove="1"[^>]* disabled/);
  // A read that was cancelled is still stopping: its own step is not shown as the removal's.
  const stopping = page({ phase: 'removing', database: DATABASE, progress: { step: 'database', processed: 3, total: 9 } });
  assert.match(stopping, /Stopping the read that was running/);
  assert.doesNotMatch(stopping, /data-step-state="(?:now|done)"/);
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
  // The guide's line on the page is the shared text link: the line itself is no control.
  assert.match(context.buildFoobarSetupSection(), /class="[^"]*ui-text-link"[^>]*data-foobar-help="1"[\s\S]*Setup instructions/);
  const button = { disabled: true, setAttribute() {}, querySelector: () => button.label, label: {} };
  const content = { innerHTML: '', querySelector: selector => (selector === '[data-foobar-asset-copy]' ? button : null) };
  const headers = [];
  context.showAppFormDialog = async (options) => {
    content.innerHTML = options.contentHtml;
    options.onMount(content, { setHeader: header => headers.push(header || null) });
  };
  await context.openUtilityFoobarGuide();
  const guide = content.innerHTML;
  assert.match(guide, /Preset[\s\S]*preset\.txt/);
  assert.doesNotMatch(guide, /Elsewhere|target="_blank"/);
  // A reference file's row is no control; its title is the link that opens the file.
  assert.match(guide, /<li class="foobar-guide-file">[\s\S]*class="[^"]*ui-text-link"[^>]*data-foobar-asset=/);
  const press = (selector, element) => content.onclick({ preventDefault() {}, target: { closest: asked => (asked === selector ? element : null) } });
  await press('[data-foobar-asset]', { dataset: { foobarAsset: url } });
  assert.match(content.innerHTML, /<pre[^>]*><code>a &lt;b&gt;<\/code>/);
  // The window's own title row turns into Back, the file's name and Copy: the file's view has no header of its own.
  assert.equal(headers.length, 1);
  assert.equal(headers[0].title, 'preset.txt');
  assert.match(headers[0].leadingHtml, /action-button[^>]*data-foobar-asset-back="1"/);
  assert.match(headers[0].trailingHtml, /ui-button[^>]*data-foobar-asset-copy="1"[\s\S]*Copy/);
  assert.doesNotMatch(content.innerHTML, /<header|data-foobar-asset-(?:back|copy)/);
  assert.equal(button.disabled, false);
  await press('[data-foobar-asset-copy]', button);
  assert.deepEqual([copied, button.label.textContent], [['a <b>'], 'Copied']);
  await press('[data-foobar-asset-back]', {});
  assert.equal(content.innerHTML, guide);
  assert.equal(headers.at(-1), null, 'Back gives the title row back to the guide');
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
  // The app's own note, each source on a line of its own; never the browser's title tooltip.
  assert.match(html, /data-hover-note="Last\.fm: 10 plays\nfoobar2000: 9 plays \(3 without an exact time\)\nAlbum Haven: 2 plays\n7 plays seen by more than one of them, counted once\.\n1 play matched by a looser time, counted once\."/);
  assert.doesNotMatch(html, / title=/);
  assert.equal(buildTrackPlaysHtml({ scrobble_count: 3 }), '<span class="album-track-table__plays">3</span>');
  assert.match(buildTrackPlaysHtml({ scrobble_count: 3, estimated: 1 }), /data-hover-note="Estimated\.[^"]*">~3</);
  assert.match(buildTrackPlaysHtml({ scrobble_count: 5, play_sources: { lastfm: null, foobar: 5, album_haven: 0, undated: 0, uncertain: 0 } }), /data-hover-note="foobar2000: 5 plays"/);
});

test('the play count note is shown beside the hovered count and hidden when the pointer moves on', () => {
  const listeners = {};
  const note = { hidden: true, style: {}, setAttribute() {}, getBoundingClientRect: () => ({ width: 200, height: 60 }) };
  let made = null;
  const document_ = {
    querySelector: () => null, addEventListener: (name, handler) => { listeners[name] = handler; },
    getElementById: () => made, createElement: () => note, body: { appendChild: (node) => { made = node; } },
  };
  load({}, {}, { document: document_, innerWidth: 1000 });
  const count = { getAttribute: () => 'Last.fm: 10 plays\nfoobar2000: 9 plays', getBoundingClientRect: () => ({ top: 300, bottom: 316, right: 900 }) };
  listeners.pointerover({ target: { closest: () => count } });
  assert.deepEqual([made, note.hidden, note.className, note.textContent], [note, false, 'hover-note', 'Last.fm: 10 plays\nfoobar2000: 9 plays']);
  assert.deepEqual([note.style.left, note.style.top], ['700px', '232px']);
  listeners.pointerover({ target: { closest: () => null } });
  assert.equal(note.hidden, true);
  listeners.pointerover({ target: { closest: () => count } });
  listeners.pointerout({ relatedTarget: null });
  assert.equal(note.hidden, true, 'the pointer left the window');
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
