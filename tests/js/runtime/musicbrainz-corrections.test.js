const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

const CASE_ROW = { field: 'title', label: 'Track 1 title', disc_number: 1, track_number: 1, current_value: 'sail out',
  proposed_value: 'Sail Out', kind: 'case', mode: 'auto', state: 'applied' };
const ARTIST_ROW = { field: 'album_artist', label: 'Album artist', disc_number: 0, track_number: 0,
  current_value: 'Fixture Singer', proposed_value: 'Fixture Band', kind: 'album_artist_renamed', mode: 'review', state: 'pending' };

function correctionItem(overrides = {}) {
  return {
    key: 'musicbrainz-correction:lumor', entity_kind: 'musicbrainz_correction', name: 'Lumor Ïvel',
    album_artist: 'Fixture Singer', year: 1974, problem_reasons: ['Data Correction Needed'],
    musicbrainz_correction: { album_key: 'lumor', correction_count: 2, corrections: [CASE_ROW, ARTIST_ROW] },
    detail_loaded: false, ...overrides,
  };
}

function loadContext({ items = [], responses = {}, owner = true, activeTab = 'problematic-files', allowed = [] } = {}) {
  const requests = [];
  const toasts = [];
  const renders = [];
  const opened = [];
  const detail = { innerHTML: '' };
  const context = {
    console,
    ButtonComponent,
    Date,
    JSON,
    state: { utility: { problematicFiles: items, activeTab } },
    document: { querySelector: () => null,
      getElementById: (id) => (id === 'navigation-tree-item-template' ? { textContent: read('music_app/templates/components/navigation-tree-item.html') } : null) },
    showToast: (message, severity) => toasts.push([severity, message]),
    renderProblematicFiles: () => renders.push('problematic-files'),
    getUtilityModalElements: () => ({ overlay: {}, detail, list: { innerHTML: '' }, sidebarLabel: {} }),
    buildAlbumArtboxHtml: ({ label }) => `<span class="album-artbox" aria-label="${label}"></span>`,
    buildUtilityAlbumArtbox: (_album, { label }) => `<span class="album-artbox" aria-label="${label}"></span>`,
    buildOnPageAlertHtml: ({ title }) => `<div class="on-page-alert">${title}</div>`,
    buildGallerySwitchHtml: ({ id, label, checked, disabled }) => `<button id="${id}" role="switch" aria-checked="${checked}"${disabled ? ' disabled' : ''}>${label}</button>`,
    openTrackModal: (album) => opened.push(['album', album]),
    refreshMusicBrainzLookupNotifications: () => renders.push('notifications'),
    renderCoverLookupDrawer: () => renders.push('drawer'),
    timers: [],
    setTimeout: (run) => { context.timers.push(run); return context.timers.length; },
    buildNotificationTaskCardHtml: (card) => JSON.stringify(card),
    formatCoverLookupTaskElapsedLabel: () => '',
    fetch: async (url, options = {}) => {
      const method = options.method || 'GET';
      requests.push([method, url, options.body ? JSON.parse(options.body) : undefined]);
      const response = responses[`${method} ${url}`] || { status: 200, body: {} };
      return { ok: response.status < 400, status: response.status, json: async () => response.body };
    },
  };
  context.window = { ButtonComponent, AlbumHavenCapabilities: {
    allows: (action) => owner && (action === 'library.metadata_matches.review' || allowed.includes(action)) } };
  vm.createContext(context);
  vm.runInContext(read('music_app/static/js/navigation-tree.js'), context);
  vm.runInContext(read('music_app/static/js/path-input.js'), context);
  for (const file of [
    'music_app/static/js/runtime/markup-format-helpers.js',
    'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/compact-data-table.js',
    'music_app/static/js/runtime/album-track-table.js',
    'music_app/static/js/runtime/utility-list-builders.js',
    'music_app/static/js/runtime/musicbrainz-corrections.js',
    'music_app/static/js/runtime/edits-queue-filter.js',
  ]) {
    vm.runInContext(read(file), context, { filename: file });
  }
  context.openMusicBrainzArtistProblem = async (key) => opened.push(['artist', key]);
  return { context, requests, toasts, renders, opened, detail };
}

const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

test('a correction\'s album name is the link that opens Album Details, and it opens the album by its own key', () => {
  const { context } = loadContext();
  const item = correctionItem();

  const html = context.buildMusicBrainzCorrectionProblemDetail(item);

  assert.match(html, new RegExp(`<h3 class="utility-detail-title"><button class="ui-text-link" type="button" data-open-problematic-album-details="1">${item.name}</button></h3>`));
  const target = context.problematicAlbumDetailsTarget({ ...item, entity_kind: 'musicbrainz_correction' });
  assert.equal(target.album_key, item.musicbrainz_correction.album_key);
  assert.equal(target.key, item.musicbrainz_correction.album_key);
  assert.equal(target.preview_only, true);
});

test('a correction shows its label, what was applied and what waits, with no Add to queue and no Apply changes', () => {
  const { context } = loadContext();
  const html = context.buildMusicBrainzCorrectionProblemDetail(correctionItem());

  assert.match(html, /alert-label--warning[^>]*>Data Correction Needed</);
  assert.match(text(html), /1 change was applied automatically \(display only; your files are unchanged\)\. 1 change waits for your approval in Settings → Edits Queue\./);
  assert.match(text(html), /Track 1 title sail out Sail Out Applied Album artist Fixture Singer Fixture Band Waiting for approval/);
  assert.doesNotMatch(html, /Add to queue|Apply changes|data-queue-musicbrainz-correction/);
});

test('the cover of an album listed for a correction opens in the cover lightbox', () => {
  const { context } = loadContext();
  context.buildAlbumDisplayCoverUrl = () => '/covers/lumor?size=thumb';
  context.buildAlbumLightboxCoverUrl = () => '/covers/lumor';
  vm.runInContext(read('music_app/static/js/runtime/album-artbox.js'), context);
  const html = context.buildMusicBrainzCorrectionProblemDetail(correctionItem());

  assert.match(html, /<div class="utility-detail-cover"><button type="button" class="utility-artbox-trigger" data-open-lightbox="1" data-cover-src="\/covers\/lumor"/);
});

test('with Write in tags, the automatic changes say they wait to be written to the files', () => {
  const { context } = loadContext();
  const item = correctionItem();
  item.musicbrainz_correction.writes_automatic = true;
  const html = context.buildMusicBrainzCorrectionProblemDetail(item);

  assert.match(text(html), /1 change was applied automatically and waits to be written to your files \(Write in tags\)\. 1 change waits for your approval/);
  assert.doesNotMatch(text(html), /display only/i);
});

test('an album compared with Discogs names Discogs as the source of its proposals', () => {
  const { context } = loadContext();
  const discogs = (row) => ({ ...row, source: 'discogs' });
  const html = context.buildMusicBrainzCorrectionProblemDetail(correctionItem({ musicbrainz_correction: {
    album_key: 'lumor', review_whole: true, corrections: [discogs(CASE_ROW), discogs(ARTIST_ROW)] } }));

  assert.match(html, /role="columnheader"[^>]*>Discogs</);
  assert.doesNotMatch(html, />MusicBrainz</);
  assert.match(text(html), /Many titles differ from Discogs/);
});

test('an album sent to review whole says nothing was applied', () => {
  const { context } = loadContext();
  const item = correctionItem({ musicbrainz_correction: { album_key: 'lumor', review_whole: true,
    corrections: [{ ...CASE_ROW, mode: 'review', state: 'pending' }] } });

  assert.match(text(context.buildMusicBrainzCorrectionProblemDetail(item)), /nothing was applied automatically: review the whole album/);
});

test('an album whose change was undone stays labelled, its row Undone, and says nothing was applied', () => {
  const { context } = loadContext();
  const item = correctionItem({ musicbrainz_correction: { album_key: 'lumor',
    corrections: [{ ...CASE_ROW, mode: 'auto', state: 'undone' }] } });
  const html = context.buildMusicBrainzCorrectionProblemDetail(item);

  assert.match(text(html), /Data Correction Needed/);
  assert.match(text(html), /Undone/);
  assert.doesNotMatch(text(html), /applied automatically|waits? for your approval/);
});

test('an album with no corrections shows nothing', () => {
  const { context } = loadContext();

  assert.equal(context.buildMusicBrainzCorrectionHtml(correctionItem({ musicbrainz_correction: { corrections: [] } })), '');
  assert.equal(context.buildMusicBrainzCorrectionHtml({ name: 'Plain' }), '');
});

test('a listed album shows the correction beneath its own detected problems, and its label up top with the others', () => {
  const { context } = loadContext();
  const album = { key: 'lumor', name: 'Lumor Ïvel', album_artist: 'Fixture Singer', tracks: [], problem_reasons: ['Missing year', 'Data Correction Needed'],
    album_problem_rows: [{ reason: 'Missing year', row_key: 'r' }], musicbrainz_correction: correctionItem().musicbrainz_correction };
  context.state.utility.selectedProblemFilters = [];
  context.getVisibleProblemSuggestions = () => [];
  context.getAvailableAlbumMoveActions = () => [];
  context.buildAlbumDisplayCoverUrl = () => '';
  context.getProblematicAlbumDisplayValue = (value, field) => (field === 'album' ? value.name : value.album_artist);
  context.getProblematicAlbumFileTypes = () => ['FLAC'];

  const html = context.buildProblematicAlbumDetail(album);

  // One label, in the entry's label row: after the album's own label and before the first section.
  assert.equal(html.split('>Data Correction Needed<').length - 1, 1);
  assert.ok(html.indexOf('Missing year') < html.indexOf('Data Correction Needed'));
  assert.ok(html.indexOf('Data Correction Needed') < html.indexOf('utility-detected-actions'));
  assert.ok(html.indexOf('Data Correction Needed') < html.indexOf('1 change was applied automatically'));
  assert.doesNotMatch(html, /Add to queue/);
});

const APPLIED = { section: 'applied', kinds: [{ kind: 'case', albums: 1, rows: 1 }], write_count: 7,
  settings: { auto_submit_bulks: false, next_run_at: null } };
const REVIEW = { section: 'review', kinds: [{ kind: 'edition_suffix', albums: 3, rows: 5 }, { kind: 'album_artist_renamed', albums: 1, rows: 1 },
  { kind: 'whole_album', albums: 1, rows: 6 }], write_count: 7, settings: { auto_submit_bulks: false, next_run_at: null } };
const ALBUM = { album_key: 'lumor', album_title: 'Lumor Ïvel', artist_name: 'Fixture Singer', year: 1974, cover_ref: null };

// The first pages the queue's one read carries (GET /edits); a kind's next page is its own read.
const FIRST_PAGES = {
  applied: { case: { albums: [{ ...ALBUM, rows: [CASE_ROW] }], next_after: '["lumor","lumor"]' } },
  review: {
    edition_suffix: { albums: [{ ...ALBUM, rows: [{ ...ARTIST_ROW, field: 'album', current_value: 'Lumor (Live)', proposed_value: 'Lumor',
      kind: 'edition_suffix', track_title: null }] }], next_after: null },
    album_artist_renamed: { albums: [{ ...ALBUM, rows: [{ ...ARTIST_ROW, track_title: null }] }], next_after: null },
    whole_album: { albums: [], next_after: null },
  },
};
const countsOnlyUrl = (section, kinds) => `/api/musicbrainz/corrections/edits?section=${section}&collapsed=${encodeURIComponent(kinds.join(','))}`;
const QUEUE_URL = '/api/musicbrainz/corrections/edits?section=all';

// A kind's first page given as `GET /edits/<kind>?section=…&limit=50` arrives in the section's one read; each section
// also answers its counts-only read (every kind collapsed), as a decision rereads them.
function queueContext(extra = {}, { allowed = [] } = {}) {
  const responses = {
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: APPLIED },
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: REVIEW },
    'GET /api/musicbrainz/corrections/edits/case?section=applied&after=%5B%22lumor%22%2C%22lumor%22%5D&limit=50': { status: 200,
      body: { albums: [{ ...ALBUM, album_key: 'sample', album_title: 'The Sample', source: 'discogs', rows: [CASE_ROW] }], next_after: null } },
    ...extra };
  for (const section of ['applied', 'review']) {
    const queue = responses[`GET /api/musicbrainz/corrections/edits?section=${section}`];
    const pages = { ...FIRST_PAGES[section] };
    for (const [key, page] of Object.entries(responses)) {
      const first = key.match(new RegExp(`^GET /api/musicbrainz/corrections/edits/(\\w+)\\?section=${section}&limit=50$`));
      if (first) pages[first[1]] = page.body;
    }
    const { pages: _given, ...counts } = queue.body;
    responses[`GET ${countsOnlyUrl(section, (counts.kinds || []).map((group) => group.kind))}`] = { status: 200, body: counts };
    queue.body = { ...counts, pages: queue.body.pages || pages };
  }
  // The one page reads both sections at once (GET /edits?section=all), waiting for approval first; it fails when
  // either section's store does.
  const parts = ['review', 'applied'].map((section) => responses[`GET /api/musicbrainz/corrections/edits?section=${section}`]);
  const failed = parts.find((part) => part.status >= 400);
  const [review, applied] = parts.map((part) => part.body);
  const one = (body, pages = body.pages) => ({ kinds: body.kinds || [], pages });
  const all = { section: 'all', sections: { review: one(review), applied: one(applied) }, write_count: applied.write_count,
    settings: applied.settings, writes_enabled: Boolean(review.writes_enabled || applied.writes_enabled),
    write_run: applied.write_run ?? review.write_run ?? null, refreshing: applied.refreshing ?? review.refreshing ?? null,
    measuring: applied.measuring ?? review.measuring ?? null };
  responses[`GET ${QUEUE_URL}`] ||= failed || { status: 200, body: all };
  const kinds = [...new Set([review, applied].flatMap((body) => (body.kinds || []).map((group) => group.kind)))].sort();
  responses[`GET ${countsOnlyUrl('all', kinds)}`] ||= failed || { status: 200, body: { ...all,
    sections: { review: one(review, {}), applied: one(applied, {}) } } };
  return loadContext({ activeTab: 'edits-queue', responses, allowed });
}

const shownRow = (html, words) => html.split('data-cdt-row-key=').find((part) => part.includes(words)) || '';

const picked = (row, albumKey = 'lumor') => ({ album_key: albumKey, field: row.field, disc_number: row.disc_number,
  track_number: row.track_number, current_value: row.current_value, proposed_value: row.proposed_value });

test('one page: every kind is a section, each row shows its own state, with no tabs and no Applied/Waiting switch', async () => {
  const { context, detail, requests } = queueContext();
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.doesNotMatch(html, /role="tablist"|data-edits-queue-tab|data-edits-queue-section/);
  assert.doesNotMatch(text(html), /Applied automatically|Waiting for approval|Data Correction MusicBrainz Look Up/);
  assert.match(text(html), /Edition or version suffix 3 albums, 5 changes.*Whole albums to review.*Case only 1 album, 1 change/,
    'the kinds waiting for approval first, then those applied automatically');
  const applied = shownRow(html, 'sail out');
  assert.match(applied, /ui-status-badge[^>]*>Applied</);
  assert.match(applied, /data-edits-queue-row-action="undo"/);
  assert.doesNotMatch(applied, /data-edits-queue-row-action="approve"/, 'an automatic change is only undone');
  const waiting = shownRow(html, 'Lumor (Live)');
  assert.match(waiting, /data-edits-queue-row-action="approve"[^>]*aria-pressed="false"/);
  assert.doesNotMatch(waiting, /ui-status-badge/, 'its Approve alone tells its state');
  assert.match(html, /id="edits-queue-auto-submit"/);
  assert.match(text(html), /Write to files \(7\)/);
  assert.deepEqual(requests.map(([, url]) => url), [QUEUE_URL], 'one read');
  assert.doesNotMatch(text(html), /look ups/, 'MusicBrainz look ups start at once: none waits here');
});

// An album on two discs whose album artist and four tracks' artists change alike, as the server joins them.
const artistPair = (joined, state = 'pending') => {
  const row = { ...ARTIST_ROW, state, artists_joined: joined };
  return { ...ALBUM, track_count: 4, rows: [row, ...[[1, 1], [1, 2], [2, 1], [2, 2]].map(([disc, track]) => ({ ...row,
    field: 'artist', label: `Track ${track} artist`, disc_number: disc, track_number: track, kind: 'track_artist_renamed' }))] };
};
const openedWithPair = (album, extra = {}) => queueContext({
  'GET /api/musicbrainz/corrections/edits?section=all': { status: 200, body: { section: 'all', write_count: 0, settings: APPLIED.settings,
    sections: { applied: { kinds: [], pages: {} }, review: { kinds: [{ kind: 'album_artist_renamed', albums: 1, rows: 5 }],
      pages: { album_artist_renamed: { albums: [album], next_after: null } } } } } }, ...extra });

test('an album artist and all its tracks\' artists changing alike are one row, across discs, and its buttons decide them all', async () => {
  const { context, detail } = openedWithPair(artistPair(true));
  await context.loadUtilityEditsQueue(true);
  const shown = context.editsQueueShownRows(vm.runInContext('editsQueueListedRows()', context));
  assert.equal(shown.length, 1);
  assert.equal(shown[0].members.length, 5, 'Approve and Undo send every change of the row');
  assert.match(text(detail.innerHTML), /all 4 tracks Artist and album artist Fixture Singer → Fixture Band/);
  assert.match(text(detail.innerHTML), /Album artist: a different name.*5/, 'the heading counts the changes the server joined');
});

test('a heading counts an album standing in both sections once', async () => {
  const kinds = (albums, rows, extra = {}) => ({ kinds: [{ kind: 'case', albums, rows, ...extra }], pages: {} });
  const heading = async (applied) => {
    const { context } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=all': { status: 200, body: { section: 'all',
      write_count: 0, settings: APPLIED.settings, sections: { applied, review: kinds(2, 5) } } } });
    await context.loadUtilityEditsQueue(true);
    return vm.runInContext('editsQueueKindCount(editsQueue.kinds[0])', context);
  };
  assert.equal(await heading(kinds(3, 4, { in_both: 1 })), '4 albums, 9 changes');
  assert.equal(await heading(kinds(3, 4)), '5 albums, 9 changes', 'until every album is stored so, as before');
});

test('changes the server does not join stay rows of their own, and so do joined ones once the album artist is decided apart', async () => {
  const apart = openedWithPair(artistPair(false));
  await apart.context.loadUtilityEditsQueue(true);
  assert.doesNotMatch(text(apart.detail.innerHTML), /Artist and album artist/);

  const { context } = openedWithPair(artistPair(true));
  await context.loadUtilityEditsQueue(true);
  const rows = vm.runInContext('editsQueueListedRows()', context);
  const parted = context.editsQueueShownRows(rows.map((row) => (row.field === 'album_artist' ? { ...row, state: 'undone' } : row)));
  assert.equal(parted.some((row) => row.fieldLabel), false);
  assert.equal(parted.length, 3, 'the album artist, and a row a disc');
});

// An album whose title loses the edition its tag takes, as the server lists the two changes.
const TITLE_CHANGE = { ...ARTIST_ROW, field: 'album', label: 'Album title', current_value: 'Lumor (Live)', proposed_value: 'Lumor',
  kind: 'edition_suffix', mode: 'auto', state: 'applied' };
const EDITION_CHANGE = { ...TITLE_CHANGE, field: 'edition', label: 'Edition', current_value: '', proposed_value: 'Live' };
const YEAR_CHANGE = { ...TITLE_CHANGE, field: 'year', label: 'Year', current_value: '2004', proposed_value: '1998', kind: 'original_year' };
const openedWithTitles = (kinds, extra = {}) => {
  const listed = Object.entries(kinds).map(([kind, rows]) => ({ kind, albums: 1, rows: rows.length }));
  const pages = Object.fromEntries(Object.entries(kinds).map(([kind, rows]) => [kind, { albums: [{ ...ALBUM, rows }], next_after: null }]));
  const queue = (applied) => ({ status: 200, body: { section: 'all', write_count: 0, settings: APPLIED.settings,
    sections: { review: { kinds: [], pages: {} }, applied } } });
  return queueContext({ 'GET /api/musicbrainz/corrections/edits?section=all': queue({ kinds: listed, pages }),
    [`GET ${countsOnlyUrl('all', Object.keys(kinds).sort())}`]: queue({ kinds: listed, pages: {} }),
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 2 } },
    'POST /api/musicbrainz/corrections/rows/redo': { status: 200, body: { decided: 2 } }, ...extra });
};
const plain = (value) => JSON.parse(JSON.stringify(value));
const listedTitles = (context) => context.editsQueueShownRows(vm.runInContext('editsQueueListedRows()', context));
const sentRows = (requests) => requests.filter(([method]) => method === 'POST').map(([, , body]) => body.rows.map((row) => row.field));

test('an album title and the edition changing with it are one row, and an edition changing alone keeps its own', async () => {
  for (const flat of [false, true]) {
    const { context, detail } = openedWithTitles({ edition_suffix: [TITLE_CHANGE, EDITION_CHANGE] });
    await context.loadUtilityEditsQueue(true);
    if (flat) assert.equal(context.editsQueueFlatRows().length, 1, 'Flat lists the same row');
    assert.deepEqual(plain(listedTitles(context).map((row) => row.members.map((member) => member.field))), [['album', 'edition']]);
    assert.match(text(detail.innerHTML), /Album title and edition Lumor \(Live\) → Lumor Edition: none → Live/);
  }

  const alone = openedWithTitles({ edition_suffix: [EDITION_CHANGE] });
  await alone.context.loadUtilityEditsQueue(true);
  assert.match(text(alone.detail.innerHTML), /Edition none → Live/);
  assert.doesNotMatch(text(alone.detail.innerHTML), /Album title and edition/);
});

test('Undo on the title and edition row sends both values and leaves one undone row; one decided before stands apart', async () => {
  const { context, requests } = openedWithTitles({ edition_suffix: [TITLE_CHANGE, EDITION_CHANGE] });
  await context.loadUtilityEditsQueue(true);
  await context.decideEditsQueueRows('undo', listedTitles(context)[0].members);
  assert.deepEqual(sentRows(requests), [['album', 'edition']]);
  assert.deepEqual(plain(listedTitles(context).map((row) => [row.members.length, row.state])), [[2, 'undone']]);
  requests.length = 0;
  await context.decideEditsQueueRows('redo', listedTitles(context)[0].members);
  assert.deepEqual(sentRows(requests), [['album', 'edition']]);

  const parted = openedWithTitles({ edition_suffix: [TITLE_CHANGE, { ...EDITION_CHANGE, state: 'undone' }] });
  await parted.context.loadUtilityEditsQueue(true);
  assert.deepEqual(plain(listedTitles(parted.context).map((row) => [row.field, row.state, row.fieldLabel ?? null])),
    [['album', 'applied', null], ['edition', 'undone', null]]);
  await parted.context.decideEditsQueueRows('undo', listedTitles(parted.context)[0].members);
  assert.deepEqual(sentRows(parted.requests), [['album']], 'the one undone before is not sent again');
  assert.deepEqual(plain(listedTitles(parted.context).map((row) => [row.members.length, row.state])), [[2, 'undone']], 'alike again, one row again');
});

test('undoing an album\'s year leaves its title and its edition applied, still as one row', async () => {
  const { context, requests } = openedWithTitles({ edition_suffix: [TITLE_CHANGE, EDITION_CHANGE], original_year: [YEAR_CHANGE] });
  await context.loadUtilityEditsQueue(true);
  await context.decideEditsQueueRows('undo', listedTitles(context).find((row) => row.field === 'year').members);
  assert.deepEqual(sentRows(requests)[0], ['year']);
  assert.deepEqual(plain(listedTitles(context).map((row) => [row.members.length, row.state])).sort(), [[1, 'undone'], [2, 'applied']]);
});

test('deciding a part of a joined change reads the queue again, and deciding all of it does not', async () => {
  const undo = { 'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 1, write_count: 0 } } };
  for (const whole of [false, true]) {
    const { context } = openedWithPair(artistPair(true), undo);
    await context.loadUtilityEditsQueue(true);
    const rows = vm.runInContext('editsQueueListedRows()', context);
    const picked = whole ? rows : rows.slice(0, 1);
    assert.equal(context.editsQueueRegroups(picked, new Set(picked.map((row) => row.id))), !whole);
  }
});

test('each decision is sent with its row\'s own section; a mixed selection sends one request per section', async () => {
  const { context, requests } = queueContext({
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 2 } } });
  await context.loadUtilityEditsQueue(true);
  const rows = vm.runInContext('editsQueueListedRows()', context);
  const automatic = rows.find((row) => row.current_value === 'sail out');
  const waiting = rows.find((row) => row.current_value === 'Lumor (Live)');

  await context.decideEditsQueueRows('undo', [automatic, waiting]);
  const sent = requests.filter(([method]) => method === 'POST');
  assert.equal(JSON.stringify(sent.map(([, url, body]) => [url, body.section, body.rows.length])), JSON.stringify([
    ['/api/musicbrainz/corrections/rows/undo', 'review', 1], ['/api/musicbrainz/corrections/rows/undo', 'applied', 1]]));
  const after = vm.runInContext('editsQueueListedRows()', context);
  assert.equal(after.find((row) => row.current_value === 'sail out').state, 'undone', 'an undone automatic row stays, Undone');
  const waited = after.find((row) => row.current_value === 'Lumor (Live)');
  assert.equal(JSON.stringify([waited?.state, waited?.section]), JSON.stringify(['undone', 'review']),
    'an undone waiting row stays where it was, Undone');
});

test('a change applied automatically shows its album, track, field, old → new, Applied and Undo in its kind\'s table', async () => {
  const { context, detail, requests } = queueContext();
  await context.loadUtilityEditsQueue(true);

  assert.match(text(detail.innerHTML), /Case only 1 album, 1 change/);
  assert.match(detail.innerHTML, /id="edits-queue-auto-submit" role="switch" aria-checked="false">Auto submit bulks/);
  assert.match(text(detail.innerHTML), /Write to files \(7\)/);
  assert.match(detail.innerHTML, /data-edits-queue-write-slot title="Writing to files is turned off on this server\."><button[^>]*data-edits-queue-write="1" disabled/,
    'writing is off unless the server turns it on');
  const table = detail.innerHTML.slice(detail.innerHTML.indexOf('id="edits-queue-case"'));
  assert.match(text(table), /Fixture Singer Lumor Ïvel 1 Title sail out → Sail Out .*Applied Undo/);
  assert.doesNotMatch(table, /data-edits-queue-row-action="approve"/, 'automatic rows are only undone');
  assert.match(text(detail.innerHTML), /Undo all/);

  await context.loadEditsQueueKindMore('case');
  assert.match(text(detail.innerHTML), /The Sample 1 Title sail out → Sail Out/);
  assert.deepEqual(requests.map(([, url]) => url), [QUEUE_URL,
    '/api/musicbrainz/corrections/edits/case?section=applied&after=%5B%22lumor%22%2C%22lumor%22%5D&limit=50'],
    'the first page comes with the queue; only the next one is its own read');
});

const MATCHER_NOTICE = { raised_at: new Date(Date.now() - 2 * 60000).toISOString(), albums: 37 };
const click = (selector, value = '1') => ({ type: 'click', preventDefault() {}, stopPropagation() {},
  target: { closest: (wanted) => (wanted === `[${selector}]` ? { getAttribute: () => value } : null) } });

test('the matcher notification: one card for a reviewer, counting the albums Data Correction Needed lists', () => {
  const { context, renders } = loadContext();
  assert.equal(context.getMusicBrainzMatcherNotices().length, 0);
  context.applyMatcherNotice(MATCHER_NOTICE);
  assert.equal(renders.at(-1), 'drawer');

  const card = JSON.parse(context.getMusicBrainzMatcherNotices().map(context.buildMusicBrainzMatcherNoticeCardHtml)[0]);
  assert.deepEqual([card.kind, card.byline, card.statusLabel, card.openLabel],
    ['matcher_tags', '37 albums differ from MusicBrainz', 'Data Correction Needed',
      'Open Problematic Files: Data Correction Needed']);
  assert.match(card.elapsedHtml, />2 min ago</);
  assert.match(card.actionsHtml, /data-dismiss-musicbrainz-matcher-notice="1"/);
  assert.equal(JSON.parse(context.buildMusicBrainzMatcherNoticeCardHtml({ ...MATCHER_NOTICE, albums: 1 })).byline,
    '1 album differs from MusicBrainz');

  context.applyMatcherNotice(null);
  assert.equal(context.getMusicBrainzMatcherNotices().length, 0);
  const reader = loadContext({ owner: false }).context;
  reader.applyMatcherNotice(MATCHER_NOTICE);
  assert.equal(reader.getMusicBrainzMatcherNotices().length, 0, 'someone who cannot review gets none');
});

test('opening the matcher notification shows Problematic Files filtered to Data Correction Needed', () => {
  const { context, opened } = loadContext();
  context.state.coverLookup = { drawerOpen: true };
  context.state.utility.selectedProblemFilters = ['Missing cover'];
  context.setUtilityActiveTab = (tab) => opened.push(['tab', tab]);
  context.openUtilityModal = (options) => { context.state.utility.selectedProblemFilters = []; opened.push(['modal', options]); };
  context.applyMatcherNotice(MATCHER_NOTICE);

  assert.equal(context.handleMusicBrainzMatcherNoticeEvent(click('data-open-musicbrainz-matcher-notice')), true);
  assert.equal(context.state.coverLookup.drawerOpen, false);
  assert.equal(JSON.stringify(opened), JSON.stringify([['tab', 'problematic-files'], ['modal', { resetSearch: true, resetSelection: true, forceLoad: true }]]));
  assert.deepEqual([...context.state.utility.selectedProblemFilters], ['Data Correction Needed'], 'that filter alone');
});

test('deleting the matcher notification dismisses it on the server, and a failure brings it back', async () => {
  const { context, requests, toasts } = loadContext({ responses: {
    'POST /api/musicbrainz/corrections/notice/dismiss': { status: 503, body: { detail: 'unavailable' } } } });
  context.applyMatcherNotice(MATCHER_NOTICE);
  assert.equal(context.handleMusicBrainzMatcherNoticeEvent(click('data-dismiss-musicbrainz-matcher-notice')), true);
  assert.equal(context.getMusicBrainzMatcherNotices().length, 0, 'gone at once');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requests.at(-1), ['POST', '/api/musicbrainz/corrections/notice/dismiss', {}]);
  assert.equal(context.getMusicBrainzMatcherNotices().length, 1);
  assert.equal(toasts.at(-1)[0], 'error');
});

test('a row names its field in words, never by its key: a bonus disc, and a field with no name of its own', () => {
  const { context } = queueContext();
  const field = (name) => context.editsQueueTableRow({ id: name, section: 'review', state: 'pending', kind: 'bonus_disc_of_album',
    album_key: 'k', field: name, current_value: 'a', proposed_value: 'b' }).cells.field;
  assert.equal(field('bonus_disc'), 'Bonus disc');
  assert.equal(field('original_year'), 'Original year');
  assert.equal(field('album'), 'Album title');
});

test('Write to files writes all as a background run: the button counts it, its card shows it, a toast ends it', async () => {
  const running = { id: 'r1', rows: 7, written: 0, albums: 0, failed: 0, running: true, started_at: '2026-12-16T12:00:00Z',
    finished_at: null, origin: 'request' };
  const { context, detail, requests, toasts } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED, writes_enabled: true, write_run: null } },
    'POST /api/musicbrainz/corrections/write': { status: 202, body: { run: running } },
    'GET /api/musicbrainz/corrections/write': { status: 200, body: { writes_enabled: true,
      write_run: { ...running, written: 7, albums: 2, running: false, finished_at: '2026-12-16T12:01:00Z' } } },
  });
  await context.loadUtilityEditsQueue(true);
  assert.match(detail.innerHTML, /<button[^>]*data-edits-queue-write="1"><span class="ui-button__content">Write to files \(7\)/);
  // As small as Approve all, Undo all and Clear applied, the buttons it shares its bar with.
  const html = detail.innerHTML;
  const bar = html.slice(html.indexOf('edits-queue-controls'), html.indexOf('</button>', html.indexOf('data-edits-queue-write=')));
  const sizes = [...bar.matchAll(/<button[^>]*class="([^"]*\bui-button\b[^"]*)"/g)]
    .map(([, classes]) => classes.match(/ui-button--(small|medium)/)?.[1]);
  assert.ok(sizes.length >= 3);
  assert.deepEqual([...new Set(sizes)], ['small']);

  await context.startEditsQueueWrite();
  assert.deepEqual(requests.at(-1), ['POST', '/api/musicbrainz/corrections/write', { all: true }]);
  assert.match(detail.innerHTML, /data-edits-queue-write-slot title="Files are being written\."><button[^>]*disabled[^>]*>.*Writing… 0 of 7/);
  const card = JSON.parse(context.getMusicBrainzWriteRuns().map(context.buildMusicBrainzWriteCardHtml)[0]);
  assert.deepEqual([card.kind, card.statusLabel, card.byline, card.actionsHtml], ['musicbrainz_write', 'Writing', '0 of 7 changes', ''],
    'no delete while it writes');

  assert.equal(context.timers.length, 1, 'one poll while it writes');
  await context.timers.shift()();
  assert.deepEqual(toasts.at(-1), ['success', 'Wrote 7 changes to files.']);
  assert.equal(context.timers.length, 0, 'no poll once it ended');
  const done = JSON.parse(context.buildMusicBrainzWriteCardHtml(context.getMusicBrainzWriteRuns()[0]));
  assert.equal(done.statusLabel, 'Written');
  assert.match(done.actionsHtml, /data-dismiss-musicbrainz-write-run="r1"/);
  const partly = JSON.parse(context.buildMusicBrainzWriteCardHtml({ ...context.getMusicBrainzWriteRuns()[0], written: 13,
    rows: 14, failed: 1 }));
  assert.deepEqual([partly.statusLabel, partly.byline], ['Partly written', '1 album not written, 13 of 14 changes written'],
    'a failure leads the line, so a narrow drawer still shows it');
  const brokeOff = JSON.parse(context.buildMusicBrainzWriteCardHtml({ ...context.getMusicBrainzWriteRuns()[0], written: 3,
    rows: 14, broke_off: true }));
  assert.deepEqual([brokeOff.statusLabel, brokeOff.byline, brokeOff.stateClass],
    ['Partly written', '3 of 14 changes written', 'is-failed'], 'a run that broke off is not told as written');
  context.setEditsQueueWriteRun({ ...running, id: 'r2' });
  context.setEditsQueueWriteRun({ ...running, id: 'r2', written: 3, running: false, broke_off: true });
  assert.deepEqual(toasts.at(-1), ['warning', 'Wrote 3 of 7 changes to files.']);
});

test('bounded interaction: a poll while files are written reads the run once, keeps one timer and repaints only the button, however many rows are listed', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const poll = async (listedRows) => {
    const counter = createInteractionCounter();
    const rows = Array.from({ length: listedRows }, (_unused, index) => ({ ...CASE_ROW, track_number: index + 1,
      current_value: `song ${index}`, proposed_value: `Song ${index}` }));
    const run = (written) => ({ id: 'r1', rows: listedRows, written, albums: 0, failed: 0, running: true,
      started_at: '2026-12-16T12:00:00Z', finished_at: null, origin: 'request' });
    const { context, requests } = queueContext({
      'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED,
        kinds: [{ kind: 'case', albums: 1, rows: listedRows }], write_count: listedRows, writes_enabled: true, write_run: run(0) } },
      'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200,
        body: { albums: [{ ...ALBUM, rows }], next_after: null } },
      'GET /api/musicbrainz/corrections/write': { status: 200, body: { writes_enabled: true, write_run: run(1) } },
    });
    await context.loadUtilityEditsQueue(true);
    const detail = { querySelector: (selector) => {
      counter.count('domQueries');
      return selector === '[data-edits-queue-write-slot]'
        ? { set outerHTML(markup) { counter.count('domMutations'); counter.count('markupBytes', markup.length); } } : null;
    } };
    context.getUtilityModalElements = () => ({ overlay: {}, detail, list: {}, sidebarLabel: {} });
    context.renderCoverLookupDrawer = () => counter.count('renderCommits');
    assert.equal(context.timers.length, 1, 'one poll is armed while it writes');
    const sent = requests.length;
    const measured = await counter.measure(async () => {
      await context.timers.shift()();
      counter.count('requests', requests.length - sent);
      counter.count('timers', context.timers.length);
    });
    assert.match(requests.at(-1)[1], /^\/api\/musicbrainz\/corrections\/write$/);
    return measured;
  };
  await measureScalePair({
    id: 'js:runtime/musicbrainz-corrections.js#scheduleEditsQueueWritePoll',
    small: 1,
    large: 500,
    run: poll,
    budgets: { requests: 1, timers: 1, renderCommits: 1, domMutations: 1, domQueries: 1, markupBytes: 600 },
    growth: { metric: 'markupBytes', largeMinusSmallMax: 8 },
  });
});

test('bounded interaction: a poll while Approve all runs reads the run once, keeps one timer and repaints only its progress, however many rows are listed', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const poll = async (listedRows) => {
    const counter = createInteractionCounter();
    const rows = Array.from({ length: listedRows }, (_unused, index) => ({ ...CASE_ROW, track_number: index + 1,
      current_value: `song ${index}`, proposed_value: `Song ${index}` }));
    const run = (checked) => ({ action: 'approve', checked, total: 4300, running: true, failed: false });
    const { context, requests } = queueContext({
      'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200,
        body: { albums: [{ ...ALBUM, rows }], next_after: null } },
      'GET /api/musicbrainz/corrections/rows/run': { status: 200, body: { run: run(1200) } },
    });
    await context.loadUtilityEditsQueue(true);
    context.setEditsQueueDeciding(run(0));
    context.renderUtilityEditsQueue();
    const detail = { querySelector: (selector) => {
      counter.count('domQueries');
      return selector === '[data-edits-queue-deciding]'
        ? { set outerHTML(markup) { counter.count('domMutations'); counter.count('markupBytes', markup.length); } } : null;
    } };
    context.getUtilityModalElements = () => ({ overlay: {}, detail, list: {}, sidebarLabel: {} });
    assert.equal(context.timers.length, 1, 'one poll is armed while it runs');
    const sent = requests.length;
    const measured = await counter.measure(async () => {
      await context.timers.shift()();
      counter.count('requests', requests.length - sent);
      counter.count('timers', context.timers.length);
    });
    assert.equal(requests.at(-1)[1], '/api/musicbrainz/corrections/rows/run');
    return measured;
  };
  await measureScalePair({
    id: 'js:runtime/musicbrainz-corrections.js#setEditsQueueDeciding',
    small: 1,
    large: 500,
    run: poll,
    budgets: { requests: 1, timers: 1, domMutations: 1, domQueries: 1, markupBytes: 700 },
    growth: { metric: 'markupBytes', largeMinusSmallMax: 0 },
  });
});

test('Write to files writes only the selected rows it can write; selected rows still waiting are not sent', async () => {
  const { context, requests, toasts } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED, writes_enabled: true } },
    'POST /api/musicbrainz/corrections/write': { status: 202, body: { run: { id: 'r2', rows: 1, written: 0, running: true } } },
  });
  await context.loadUtilityEditsQueue(true);
  const applied = "editsQueueShownListedRows().find((row) => row.section === 'applied')";
  const select = () => vm.runInContext(`editsQueue.selected = new Set([${applied}.id])`, context);
  select();

  await context.startEditsQueueWrite();
  assert.deepEqual(requests.at(-1), ['POST', '/api/musicbrainz/corrections/write', { rows: [picked(CASE_ROW)] }]);

  select();
  vm.runInContext(`${applied}.members.forEach((member) => { member.state = 'pending'; })`, context);
  const sent = requests.length;
  await context.startEditsQueueWrite();
  assert.equal(requests.length, sent);
  assert.match(toasts.at(-1)[1], /approve them first/);
});

// An Edit Tags save the server never took, as the device keeps it (pending-tag-edits.js): its album with each
// track's place and tags, and the new values by file.
const UNSAVED = { id: 'save-1', state: 'waiting', album: { key: 'lumor', name: 'Lumor Ïvel', album_artist: 'Fixture Singer',
  tracks: [{ path: 'Fixture/Lumor/01.flac', disc_number: 1, track_number: 1, title: 'sail out', year: '1974' },
    { path: 'Fixture/Lumor/02.flac', disc_number: 1, track_number: 2, title: 'Harbour', year: '1974' }] },
  updates: { 'Fixture/Lumor/01.flac': { title: 'Sail Away', year: '1975' }, 'Fixture/Lumor/02.flac': { year: '1975' } } };
// Where an unanswered save's changes are listed: each in its field's kind, every other field under Other tags.
const UNSAVED_TITLE = /Track title: substantial change 1 album, 1 change/;
const UNSAVED_YEAR = /Original release year 1 album, 2 changes/;

function withUnsavedSaves(context, saves) {
  const sent = [];
  context.unsavedListeners = [];
  context.window.AlbumHavenPendingTagEdits = { unsaved: () => saves, resend: (ids) => sent.push([...ids]),
    subscribe: (listener) => { context.unsavedListeners.push(listener); return () => {}; } };
  return sent;
}

test('a broken file is listed under Broken files as "track will be deleted", waiting for approval', async () => {
  const broken = { field: 'file', disc_number: 1, track_number: 8, current_value: 'Prelude Fragment', proposed_value: 'delete',
    kind: 'broken_file', mode: 'review', state: 'pending', track_title: 'Prelude Fragment' };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'broken_file', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.review, broken_file: { albums: [{ ...ALBUM, rows: [broken] }], next_after: null } } } } });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.match(text(html), /Broken files 1 album, 1 change/);
  const row = shownRow(html, 'Prelude Fragment');
  assert.match(text(row), /8 · Prelude Fragment.*track will be deleted/);
  assert.doesNotMatch(text(row.slice(row.indexOf('>') + 1)), /delete →|→ delete|\bfile\b/,
    'neither the stored value nor the field name is shown');
  assert.match(row, /data-edits-queue-row-action="approve"/);
});

test('an album title typed and kept says on its waiting row that only an approval applies it', async () => {
  const typed = { field: 'album', disc_number: 0, track_number: 0, current_value: 'lumor ivel typed', proposed_value: 'Lumor Ïvel',
    kind: 'case', mode: 'review', state: 'pending', by_hand: true };
  const plain = { ...typed, current_value: 'lumor ivel other', by_hand: false };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'case', albums: 2, rows: 2 }],
    pages: { ...FIRST_PAGES.review, case: { albums: [{ ...ALBUM, rows: [typed] },
      { ...ALBUM, album_key: 'lumor-other', rows: [plain] }], next_after: null } } } } });
  await context.loadUtilityEditsQueue(true);
  const row = shownRow(detail.innerHTML, 'lumor ivel typed');

  assert.match(text(row), /lumor ivel typed.*Renamed by hand: applied only when approved/);
  assert.match(row, /class="small-alert small-alert--info[^"]*"[^>]*aria-label="Renamed by hand: applied only when approved/);
  assert.match(row, /data-edits-queue-row-action="approve"/);
  assert.doesNotMatch(shownRow(detail.innerHTML, 'lumor ivel other'), /Renamed by hand/, 'no other row says so');
});

test('a broken file that stayed shows why on its waiting row, as a warning', async () => {
  const broken = { field: 'file', disc_number: 1, track_number: 8, current_value: 'Prelude Fragment', proposed_value: 'delete',
    kind: 'broken_file', mode: 'review', state: 'pending', track_title: 'Prelude Fragment',
    reason: '08 - Prelude Fragment.flac plays now, so it was not removed.' };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'broken_file', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.review, broken_file: { albums: [{ ...ALBUM, rows: [broken] }], next_after: null } } } } });
  await context.loadUtilityEditsQueue(true);
  const row = shownRow(detail.innerHTML, 'Prelude Fragment');

  assert.match(text(row), /track will be deleted.*08 - Prelude Fragment\.flac plays now, so it was not removed\./);
  assert.match(row, /class="small-alert small-alert--warning[^"]*"[^>]*aria-label="08 - Prelude Fragment\.flac plays now/);
});

test('a folder whose files were not moved shows why on its row, as a warning', async () => {
  const reason = 'This folder holds another disc of the album, so nothing was moved.';
  const folder = { field: 'folder', disc_number: 0, track_number: 0, current_value: 'Harbour extra', proposed_value: 'Harbour',
    kind: 'album_folder', mode: 'review', state: 'pending', local_track_id: 4 };
  for (const [row, shown] of [[{ ...folder, reason }, true], [folder, false]]) {
    const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
      ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'album_folder', albums: 1, rows: 1 }],
      pages: { ...FIRST_PAGES.review, album_folder: { albums: [{ ...ALBUM, rows: [row] }], next_after: null } } } } });
    await context.loadUtilityEditsQueue(true);
    assert.match(text(detail.innerHTML), /Harbour extra/);
    assert.equal(detail.innerHTML.includes(`aria-label="${reason}`), shown);
  }
});

test('an artist rename is one Artist renamed section: each album\'s album artist and its tracks under the old name', async () => {
  const rename = { field: 'album_artist', disc_number: 0, track_number: 0, current_value: 'LMN', proposed_value: 'Lund Moor Nash',
    kind: 'artist_rename', mode: 'review', state: 'pending' };
  const track = { ...rename, field: 'artist', disc_number: 1, track_number: 2, track_title: 'Glow' };
  const albums = [{ ...ALBUM, album_key: 'ember', album_title: 'Ember', artist_name: 'LMN', rows: [rename, track] },
    { ...ALBUM, album_key: 'tide', album_title: 'Tide', artist_name: 'LMN', rows: [rename] }];
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'artist_rename', albums: 2, rows: 3 }],
    pages: { ...FIRST_PAGES.review, artist_rename: { albums, next_after: null } } } } });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.equal((html.match(/data-edits-queue-kind-body="artist_rename"/g) || []).length, 1, 'one section');
  for (const album of ['Ember', 'Tide']) {
    const row = shownRow(html, album);
    assert.match(row, /data-cdt-column="artist"[^>]*>LMN</, `${album}: under its artist`);
    assert.match(row, /data-cdt-column="field"[^>]*>Album artist</, `${album}: its album artist`);
    assert.match(text(row), /LMN → Lund Moor Nash/, `${album}: the change`);
    assert.match(row, /data-edits-queue-row-action="approve"/, `${album}: waits for approval`);
  }
  const glow = shownRow(html, 'Glow');
  assert.match(glow, /data-cdt-column="field"[^>]*>Artist</, 'a track still under the old name is its Artist');
  assert.match(text(glow), /2 · Glow.*LMN → Lund Moor Nash/, 'with its track shown');
  assert.doesNotMatch(html, /ui-status-badge--small">Artist rename</, 'no badge: its section says it');
});

test('an Edit Tags save lists no change for a tag it leaves as it was', async () => {
  const { context, detail } = queueContext();
  withUnsavedSaves(context, [{ ...UNSAVED, updates: { 'Fixture/Lumor/01.flac': { title: 'sail out', year: '1975' },
    'Fixture/Lumor/02.flac': { title: 'Harbour' } } }]);
  await context.loadUtilityEditsQueue(true);
  const rows = Array.from(vm.runInContext('editsQueueUnsavedRows(editsQueueUnsavedSaves())', context));
  assert.deepEqual(rows.map((row) => [row.field, row.current_value, row.proposed_value]), [['year', '1974', '1975']]);
  assert.equal((detail.innerHTML.match(/>Manual edit</g) || []).length, 2, 'one row, in the desktop Change cell and the phone cell');
  assert.doesNotMatch(text(detail.innerHTML), /sail out → sail out|Harbour → Harbour/);
});

test('an Edit Tags save with no answer is listed in its fields\' kinds like any applied change, Applied with Undo, never with its file paths', async () => {
  const { context, detail } = queueContext();
  withUnsavedSaves(context, [{ ...UNSAVED, updates: { ...UNSAVED.updates,
    'Fixture/Lumor/02.flac': { year: '1975', genre: 'Chamber Folk' } } }]);
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.doesNotMatch(text(html), /not saved yet/i, 'no section or badge of its own');
  assert.doesNotMatch(html, /data-edits-queue-kind-group="unsaved_edit"/);
  assert.match(text(html), UNSAVED_TITLE);
  assert.match(text(html), UNSAVED_YEAR);
  assert.match(text(html), /Other tags 1 album, 1 change/);
  for (const words of ['Sail Away', '1975', 'Chamber Folk']) {
    const row = shownRow(html, words);
    assert.match(row, /ui-status-badge[^>]*>Applied</, `${words}: Applied`);
    assert.match(row, /data-edits-queue-row-action="undo"/, `${words}: Undo`);
    assert.doesNotMatch(row, /data-edits-queue-row-action="approve"/);
    assert.match(row, /data-cdt-column="change"[^>]*>.*ui-status-badge--small">Manual edit</s, `${words}: marked as the user's own edit`);
  }
  assert.equal((html.match(/>Manual edit</g) || []).length, 6, 'its three rows, in the desktop Change cell and the phone cell');
  for (const words of ['Sail Out', 'Lumor (Live)']) assert.doesNotMatch(shownRow(html, words), /Manual edit/, `${words}: a matcher row is not`);
  assert.match(text(html), /Fixture Singer Lumor Ïvel 1 · sail out Title sail out → Sail Away/);
  assert.match(text(html), /Fixture Singer Lumor Ïvel all 2 tracks Year 1974 → 1975/);
  assert.doesNotMatch(html, /C:\/Fixture/, 'no file path reaches the page');
  assert.match(text(html), /Write to files \(11\)/, 'still a Data Correction: Write to files counts them with the stored rows');
});

test('Undo on an unanswered Edit Tags save discards it: its rows leave, nothing is sent, and the view rereads the confirmed tags', async () => {
  const { context, detail, requests } = queueContext();
  const refreshes = [];
  const storage = new Map([['albumHaven.pendingTagEdits', JSON.stringify([{ id: 'save-1', state: 'waiting',
    album: UNSAVED.album, payload: { confirmed: true, client_request_id: 'save-1', album: UNSAVED.album, updates: UNSAVED.updates } }])]]);
  // The device's real store of unsaved saves, as the app loads it.
  Object.assign(context, { getLocalStorageItem: (key, fallback) => (storage.has(key) ? storage.get(key) : fallback),
    setLocalStorageItem: (key, value) => storage.set(key, value), setTimeout: () => 0, clearTimeout() {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    refreshCurrentViewAfterBackgroundCompletion: async () => { refreshes.push('library'); } });
  context.window.dispatchEvent ||= () => true;
  vm.runInContext(read('music_app/static/js/runtime/pending-tag-edits.js'), context);
  await context.loadUtilityEditsQueue(true);
  assert.match(text(detail.innerHTML), UNSAVED_TITLE);
  const before = requests.length;

  const row = vm.runInContext("editsQueueShownListedRows().find((entry) => entry.save_id === 'save-1' && entry.field === 'title')", context);
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'undo', 'data-edits-queue-row-id': row.id }),
    preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));

  assert.doesNotMatch(text(detail.innerHTML), /Sail Away|1974 → 1975/, 'the save\'s rows leave');
  assert.equal(context.window.AlbumHavenPendingTagEdits.unsaved().length, 0, 'the save is discarded');
  assert.equal(JSON.parse(storage.get('albumHaven.pendingTagEdits')).length, 0, 'and never sent again');
  assert.equal(JSON.stringify(refreshes), '["library"]', 'the view rereads the tags the library holds');
  assert.equal(requests.length, before, 'no server row to undo');
  assert.match(text(detail.innerHTML), /Write to files \(7\)/);
});

test('the Edits Queue opened again shows its rows once before its read and once with the answer', async () => {
  const { context, detail } = queueContext();
  await context.loadUtilityEditsQueue(true);
  let renders = 0;
  let html = detail.innerHTML;
  Object.defineProperty(detail, 'innerHTML', { get: () => html, set: (value) => { renders += 1; html = value; } });
  const read = context.loadUtilityEditsQueue(true, { render: false });
  assert.equal(renders, 0, 'the tab that opens it renders it');
  context.renderUtilityEditsQueue();
  assert.match(text(html), /Write to files \(7\)/, 'the rows of the last read show at once');
  await read;
  assert.equal(renders, 2);
});

test('a save that settles while the Edits Queue is open leaves its rows at once, with no read', async () => {
  const { context, detail, requests } = queueContext();
  const saves = [UNSAVED];
  withUnsavedSaves(context, saves);
  await context.loadUtilityEditsQueue(true);
  await context.loadUtilityEditsQueue(true);
  assert.equal(context.unsavedListeners.length, 1, 'the queue listens once');
  assert.match(text(detail.innerHTML), /Sail Away/);
  const before = requests.length;
  saves.length = 0;
  context.unsavedListeners[0]();
  assert.doesNotMatch(text(detail.innerHTML), /Sail Away|Track title|Original release year/);
  assert.match(text(detail.innerHTML), /Write to files \(7\)/);
  assert.equal(requests.length, before);
});

test('with no unsaved Edit Tags saves the page lists none of their kinds', async () => {
  const { context, detail } = queueContext();
  withUnsavedSaves(context, []);
  await context.loadUtilityEditsQueue(true);
  assert.doesNotMatch(text(detail.innerHTML), /Track title|Original release year|Other tags/);
});

test('Write to files sends the unsaved Edit Tags saves again with the stored rows; picked ones alone when picked', async () => {
  const { context, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW, writes_enabled: true } },
    'POST /api/musicbrainz/corrections/write': { status: 202, body: { run: { id: 'r3', rows: 7, written: 0, running: true } } },
  });
  const sent = withUnsavedSaves(context, [UNSAVED, { ...UNSAVED, id: 'save-2' }]);
  await context.loadUtilityEditsQueue(true);

  await context.startEditsQueueWrite();
  assert.deepEqual(sent, [['save-1', 'save-2']]);
  assert.deepEqual(requests.at(-1), ['POST', '/api/musicbrainz/corrections/write', { all: true }]);

  vm.runInContext("editsQueue.selected = new Set(editsQueueShownListedRows().filter((row) => row.save_id === 'save-2').map((row) => row.id))", context);
  const before = requests.length;
  await context.startEditsQueueWrite();
  assert.deepEqual(sent.at(-1), ['save-2']);
  assert.equal(requests.length, before, 'no stored row was picked: nothing else is written');
});

test('with writing turned off on the server, Write to files still sends the unsaved Edit Tags saves again, and only them', async () => {
  const { context, detail, requests } = queueContext();
  const sent = withUnsavedSaves(context, [UNSAVED]);
  await context.loadUtilityEditsQueue(true);
  assert.match(detail.innerHTML, /<span data-edits-queue-write-slot><button[^>]*data-edits-queue-write="1">/, 'usable');

  const before = requests.length;
  await context.startEditsQueueWrite();
  assert.deepEqual(sent, [['save-1']]);
  assert.equal(requests.length, before, 'no stored row is written while writing is off');
});

test('an unsaved Edit Tags save made since the queue was read is listed when it is shown again, with no read', async () => {
  const { context, detail, requests } = queueContext();
  const saves = [];
  withUnsavedSaves(context, saves);
  await context.loadUtilityEditsQueue(true);
  saves.push(UNSAVED);
  const before = requests.length;
  await context.loadUtilityEditsQueue();
  assert.match(text(detail.innerHTML), UNSAVED_TITLE);
  assert.match(text(detail.innerHTML), UNSAVED_YEAR);
  assert.equal(requests.length, before);
});

test('with the server out of reach, the Edits Queue still lists the unsaved Edit Tags saves under the alert, and the next open reads again', async () => {
  const { context, detail, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 503, body: { detail: 'Unavailable' } } });
  const sent = withUnsavedSaves(context, [UNSAVED]);
  await context.loadUtilityEditsQueue(true);
  assert.match(text(detail.innerHTML), /Edits Queue unavailable/);
  assert.match(text(detail.innerHTML), UNSAVED_TITLE);
  assert.match(text(detail.innerHTML), UNSAVED_YEAR);
  assert.doesNotMatch(text(detail.innerHTML), /Whole albums to review/, 'no stored kind is shown without its read');
  assert.match(text(detail.innerHTML), /Write to files \(3\)/);
  await context.startEditsQueueWrite();
  assert.deepEqual(sent, [['save-1']]);

  const before = requests.length;
  await context.loadUtilityEditsQueue();
  assert.deepEqual(requests.slice(before).map(([, url]) => url), [QUEUE_URL],
    'a failed read is not kept as the queue');
});

test('Approve on a selection of unanswered Edit Tags saves alone sends nothing; Undo discards their saves, with no server request', async () => {
  const { context, requests } = queueContext();
  const discarded = [];
  withUnsavedSaves(context, [UNSAVED]);
  context.window.AlbumHavenPendingTagEdits.discard = (id) => discarded.push(id);
  await context.loadUtilityEditsQueue(true);
  const pick = "editsQueue.selected = new Set(editsQueueShownListedRows().filter((row) => row.save_id).map((row) => row.id))";
  vm.runInContext(pick, context);
  const before = requests.length;
  await context.decideEditsQueueTop('approve');
  assert.equal(requests.length, before, 'already applied: never Approve all of the page in their place');
  vm.runInContext(pick, context);
  await context.decideEditsQueueTop('undo');
  assert.equal(JSON.stringify(discarded), '["save-1"]', 'each save once');
  assert.equal(requests.filter(([method]) => method === 'POST').length, 0);
});

test('Undo all discards the unanswered Edit Tags saves too', async () => {
  const { context, requests } = queueContext({
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 1 } } });
  const discarded = [];
  withUnsavedSaves(context, [UNSAVED, { ...UNSAVED, id: 'save-2' }]);
  context.window.AlbumHavenPendingTagEdits.discard = (id) => discarded.push(id);
  await context.loadUtilityEditsQueue(true);
  await context.decideEditsQueueTop('undo');
  assert.equal(JSON.stringify(discarded), '["save-1","save-2"]');
  assert.equal(JSON.stringify(requests.filter(([method]) => method === 'POST').map(([, , body]) => body)), '[{"all":true}]',
    'and the stored rows of both sections, in one run');
});

test('one top Approve all and Undo all, rows with hollow Approve and Undo, no buttons per kind', async () => {
  const { context, detail } = queueContext();
  await context.loadUtilityEditsQueue(true);

  assert.equal((detail.innerHTML.match(/data-edits-queue-top-action="approve"/g) || []).length, 1);
  assert.match(detail.innerHTML, /ui-button--tonal[^>]*data-edits-queue-top-action="approve"[^>]*aria-pressed="false"[^>]*>.*Approve all/s);
  assert.match(text(detail.innerHTML), /Whole albums to review 1 album, 6 changes/);
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-approve-kind|Approve kind/);
  assert.match(text(detail.innerHTML), /Fixture Singer Lumor Ïvel Album title Lumor \(Live\) → Lumor .*Approve Undo/);
  assert.doesNotMatch(text(detail.innerHTML), /Skip|Accept/, 'a change is approved or undone');
});

test('a decision that covered more changes than were sent has the queue read again: every one shows it', async () => {
  // An untagged folder is one release or none: the server decides the album of one song for all of them.
  const songs = (state) => ({ ...APPLIED, section: 'all', sections: { applied: { kinds: [], pages: {} }, review: {
    kinds: [{ kind: 'loose_track', albums: 2, rows: 2 }], pages: { loose_track: { next_after: null, albums: [1, 2].map((number) => ({
      ...ALBUM, album_key: `loose-track:${number}`, rows: [{ ...ARTIST_ROW, field: 'album', kind: 'loose_track', state,
        track_title: `Song ${number}` }] })) } } } } });
  const queue = { status: 200, body: songs('pending') };
  const { context } = queueContext({ [`GET ${QUEUE_URL}`]: queue,
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 2 } } });
  await context.loadUtilityEditsQueue(true);
  const rows = () => vm.runInContext('editsQueueListedRows()', context);
  assert.deepEqual([...rows()].map((row) => row.state), ['pending', 'pending']);
  queue.body = songs('approved');

  await context.decideEditsQueueRows('approve', [rows()[0]]);
  assert.deepEqual([...rows()].map((row) => row.state), ['approved', 'approved']);
});

test('a row decision sends the row by its change, updates it in place and rereads only the counts', async () => {
  const { context, detail, requests } = queueContext({
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 1 } },
    'POST /api/musicbrainz/corrections/rows/unapprove': { status: 200, body: { decided: 1 } },
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 1 } },
    'POST /api/musicbrainz/corrections/rows/redo': { status: 200, body: { decided: 1 } } });
  await context.loadUtilityEditsQueue(true);
  const before = requests.length;
  const row = () => vm.runInContext("editsQueueListedRows().find((entry) => entry.kind === 'album_artist_renamed')", context);
  const place = () => vm.runInContext('editsQueueListedRows().map((entry) => entry.id)', context).indexOf(row().id);
  const stood = place();

  await context.decideEditsQueueRows('approve', [row()]);
  assert.equal(row().state, 'approved');
  assert.match(detail.innerHTML, /ui-button--primary[^>]*data-edits-queue-row-action="approve"[^>]*aria-pressed="true"/);
  await context.decideEditsQueueRows('unapprove', [row()]);
  assert.equal(row().state, 'pending');
  await context.decideEditsQueueRows('undo', [row()]);
  assert.deepEqual([row().state, row().section], ['undone', 'review'], 'an undone waiting row keeps its place');
  assert.match(detail.innerHTML, /data-edits-queue-row-action="redo"/);
  const sent = requests.slice(before);
  // A filter that no longer lists the new state takes the row only with the next read of the queue.
  vm.runInContext("editsQueue.filter.states = ['pending']", context);
  await context.decideEditsQueueRows('redo', [row()]);
  vm.runInContext('editsQueue.filter.states = []', context);
  assert.deepEqual([row().state, row().section, place()], ['approved', 'review', stood], 'redone, it keeps its place too');
  const counts = countsOnlyUrl('all', ['album_artist_renamed', 'case', 'edition_suffix', 'whole_album']);

  assert.deepEqual(sent.map(([method, url, body]) => [method, url, body]), [
    ['POST', '/api/musicbrainz/corrections/rows/approve', { section: 'review', rows: [picked(ARTIST_ROW)] }],
    ['GET', counts, undefined],
    ['POST', '/api/musicbrainz/corrections/rows/unapprove', { section: 'review', rows: [picked(ARTIST_ROW)] }],
    ['GET', counts, undefined],
    ['POST', '/api/musicbrainz/corrections/rows/undo', { section: 'review', rows: [picked(ARTIST_ROW)] }],
    ['GET', counts, undefined],
  ]);
  assert.deepEqual(requests.slice(before + sent.length)[0].slice(0, 3),
    ['POST', '/api/musicbrainz/corrections/rows/redo', { section: 'review', rows: [picked(ARTIST_ROW)] }]);
});

test('a row of an album track order decides and updates the whole order, under its kind label', async () => {
  // One proposal per album, decided from any of its rows with the existing row buttons.
  const order = (track, from, to) => ({ field: 'track_number', disc_number: 1, track_number: track, current_value: from,
    proposed_value: to, kind: 'track_order', mode: 'review', state: 'pending', track_title: `Song ${track}` });
  const { context, detail, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [...REVIEW.kinds, { kind: 'track_order', albums: 1, rows: 2 }] } },
    'GET /api/musicbrainz/corrections/edits/track_order?section=review&limit=50': { status: 200,
      body: { albums: [{ ...ALBUM, rows: [order(1, '1', '2'), order(2, '2', '1')] }], next_after: null } },
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 2 } } });
  await context.loadUtilityEditsQueue(true);
  assert.match(text(detail.innerHTML), /MBID: Track order differs 1 album, 2 changes/);
  const rows = () => vm.runInContext("editsQueueListedRows().filter((entry) => entry.kind === 'track_order')", context);
  const before = requests.length;

  await context.decideEditsQueueRows('approve', [rows()[1]]);

  assert.equal(JSON.stringify(rows().map((row) => row.state)), '["approved","approved"]');
  assert.equal(JSON.stringify(requests[before].slice(0, 3)), JSON.stringify(['POST', '/api/musicbrainz/corrections/rows/approve',
    { section: 'review', rows: [picked(order(2, '2', '1')), picked(order(1, '1', '2'))] }]));
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-approve-kind|Approve kind/);
});

test('undoing one applied field of an album leaves its other fields applied', async () => {
  const field = (name, from, to, kind) => ({ field: name, disc_number: 0, track_number: 0, current_value: from,
    proposed_value: to, kind, mode: 'auto', state: 'applied', track_title: null });
  const year = field('year', '1994', '1977', 'original_year');
  const title = field('album', 'Lantern Sessions', 'Harbour Lantern', 'album_title');
  const { context, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED,
      kinds: [...APPLIED.kinds, { kind: 'original_year', albums: 1, rows: 1 }, { kind: 'album_title', albums: 1, rows: 1 }] } },
    'GET /api/musicbrainz/corrections/edits/original_year?section=applied&limit=50': { status: 200,
      body: { albums: [{ ...ALBUM, rows: [year] }], next_after: null } },
    'GET /api/musicbrainz/corrections/edits/album_title?section=applied&limit=50': { status: 200,
      body: { albums: [{ ...ALBUM, rows: [title] }], next_after: null } },
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 1 } } });
  await context.loadUtilityEditsQueue(true);
  const states = () => vm.runInContext(
    "Object.fromEntries(editsQueueListedRows().filter((row) => row.section === 'applied').map((row) => [row.kind, row.state]))", context);
  assert.equal(JSON.stringify(states()), JSON.stringify({ case: 'applied', original_year: 'applied', album_title: 'applied' }));
  const before = requests.length;

  await context.decideEditsQueueRows('undo',
    [vm.runInContext("editsQueueListedRows().find((row) => row.kind === 'original_year')", context)]);

  assert.equal(JSON.stringify(states()), JSON.stringify({ case: 'applied', original_year: 'undone', album_title: 'applied' }));
  assert.equal(JSON.stringify(requests[before].slice(0, 3)), JSON.stringify(['POST', '/api/musicbrainz/corrections/rows/undo',
    { section: 'applied', rows: [picked(year)] }]));
});

test('empty disc numbers filled in are one row of the album, from none', async () => {
  const fill = (track) => ({ id: `d${track}`, field: 'disc_number', disc_number: 0, track_number: track, current_value: '0',
    proposed_value: '2', kind: 'disc_split', mode: 'review', state: 'pending', track_title: `Song ${track}`, track_count: 9 });
  const { context, detail } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [...REVIEW.kinds, { kind: 'disc_missing', albums: 1, rows: 3 }] } },
    'GET /api/musicbrainz/corrections/edits/disc_missing?section=review&limit=50': { status: 200,
      body: { albums: [{ ...ALBUM, rows: [1, 2, 3].map(fill) }], next_after: null } } });
  await context.loadUtilityEditsQueue(true);
  assert.match(text(detail.innerHTML), /Disc number missing 1 album, 3 changes/);
  const html = detail.innerHTML.slice(detail.innerHTML.indexOf('id="edits-queue-disc_missing"')).split('</details>')[0];
  assert.equal(html.match(/data-edits-queue-row="/g).length, 1);
  assert.match(text(html), /tracks 1–3 Disc number none → 2/);
  assert.doesNotMatch(text(html), /move/);
});

test('an album track order is one row with one Approve, and shows at once where each song goes', async () => {
  // The whole order is the one change, so one row per album;
  // its moves stand in the row, with nothing to open. Title and credit fixes of those tracks stay their own rows.
  const order = (track, field, from, to, id) => ({ id, field, disc_number: 1, track_number: track, current_value: from,
    proposed_value: to, kind: 'track_order', mode: 'review', state: 'pending', track_title: `Song ${track}`, track_count: 4 });
  const moves = [order(1, 'track_number', '1', '3', 'm1'), order(2, 'track_number', '2', '1', 'm2'),
    order(3, 'track_number', '3', '2', 'm3'), order(3, 'disc_number', '1', '2', 'm4')];
  const { context, detail, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [...REVIEW.kinds, { kind: 'track_order', albums: 1, rows: 4 }] } },
    'GET /api/musicbrainz/corrections/edits/track_order?section=review&limit=50': { status: 200,
      body: { albums: [{ ...ALBUM, rows: moves }], next_after: null } },
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 4 } } });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML.slice(detail.innerHTML.indexOf('id="edits-queue-track_order"'),
    detail.innerHTML.indexOf('<details class="album-track-table__disc album-track-table__disc--collapsible" data-edits-queue-kind-group="case"'));

  assert.equal(html.match(/data-edits-queue-row="/g).length, 1);
  assert.equal(html.match(/data-edits-queue-row-action="approve"/g).length, 1);
  assert.match(text(html), /tracks 1–3 Track order 3 songs change places/);
  // The desktop Change cell and the phone summary each carry the list, neither behind a line to open.
  assert.equal(html.match(/<div class="edits-queue-order">/g).length, 2);
  assert.doesNotMatch(html, /<details[^>]*edits-queue-order|edits-queue-order[^<]*<summary/);
  assert.deepEqual([...html.matchAll(/<li[^>]*>([\s\S]*?)<\/li>/g)].slice(0, 4).map(([, item]) => text(item.replace(/<\/span>/, ' </span>'))), [
    'Song 1 Track 1 → Track 3', 'Song 2 Track 2 → Track 1', 'Song 3 Track 3 → Track 2',
    'Song 3 Disc 1 → Disc 2']);
  // Titles that stand on each other's songs: the files stay, each place takes the title of the song it holds.
  const crossed = (track, from, to) => ({ field: 'title', disc_number: 1, track_number: track, current_value: from, proposed_value: to, track_title: from });
  const titles = context.buildEditsQueueOrderHtml({ album_key: 'x', members: [crossed(1, 'Amber Gate', 'Low Tide'), crossed(3, 'Low Tide', 'Amber Gate')] });
  assert.match(text(titles.replace(/<\/span>/g, ' </span>')), /^2 tracks take each other’s titles Track 1 title Amber Gate → Low Tide Track 3 title Low Tide → Amber Gate$/);

  const row = vm.runInContext("editsQueueShownListedRows().find((entry) => entry.kind === 'track_order')", context);
  const before = requests.length;
  await context.decideEditsQueueRows('approve', row.members);
  assert.deepEqual(requests[before][2].rows.map((picked) => [picked.field, picked.track_number]),
    [['track_number', 1], ['track_number', 2], ['track_number', 3], ['disc_number', 3]]);
});

test('a selection larger than one request takes is sent in turns of 500 rows', async () => {
  const { context, requests } = queueContext({
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 500 } } });
  await context.loadUtilityEditsQueue(true);
  const rows = Array.from({ length: 1001 }, (_, index) => ({ ...ARTIST_ROW, section: 'review', album_key: `album-${index}`,
    id: `row-${index}` }));

  await context.decideEditsQueueRows('approve', rows);

  assert.deepEqual(requests.filter(([method]) => method === 'POST').map(([, , body]) => body.rows.length), [500, 500, 1]);
});

test('the top pair decides the selection, else all of the page (Approve: what waits); a fully approved scope clears its approvals', async () => {
  const { context, requests } = queueContext({
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 2 } },
    'POST /api/musicbrainz/corrections/rows/unapprove': { status: 200, body: { decided: 1 } },
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 1 } } });
  await context.loadUtilityEditsQueue(true);
  const posts = () => requests.filter(([method]) => method === 'POST').map(([, url, body]) => [url, body]);

  await context.decideEditsQueueTop('approve');
  vm.runInContext("editsQueue.selected = new Set([editsQueueListedRows().find((row) => row.kind === 'album_artist_renamed').id])", context);
  await context.decideEditsQueueTop('approve');
  vm.runInContext("editsQueue.selected = new Set([editsQueueListedRows().find((row) => row.kind === 'album_artist_renamed').id])", context);
  await context.decideEditsQueueTop('approve');
  await context.decideEditsQueueTop('undo');

  assert.deepEqual(posts(), [
    ['/api/musicbrainz/corrections/rows/approve', { all: true }],
    ['/api/musicbrainz/corrections/rows/approve', { section: 'review', rows: [picked(ARTIST_ROW)] }],
    ['/api/musicbrainz/corrections/rows/unapprove', { section: 'review', rows: [picked(ARTIST_ROW)] }],
    ['/api/musicbrainz/corrections/rows/undo', { all: true }],
  ]);
});

test('Undo all runs in the background: every button waits, only the progress repaints, and the end reads the queue again', async () => {
  const run = { action: 'undo', checked: 0, total: 4300, running: true, failed: false };
  const progress = { status: 200, body: { run: { ...run, checked: 1200 } } };
  const { context, detail, requests, toasts } = queueContext({
    'POST /api/musicbrainz/corrections/rows/undo': { status: 202, body: { run } },
    'GET /api/musicbrainz/corrections/rows/run': progress });
  context.buildOnPageAlertHtml = ({ title, progress: { label, value } }) => `<div class="on-page-alert">${title} ${label} ${Math.round(value)}%</div>`;
  await context.loadUtilityEditsQueue(true);
  const buttons = () => [...detail.innerHTML.matchAll(/<button\b[^>]*data-edits-queue-(?:top-action|row-action|clear-applied|write)=[^>]*>/g)].map(([tag]) => tag);
  assert.ok(buttons().some((tag) => !/ disabled/.test(tag)));

  await context.decideEditsQueueTop('undo');

  assert.match(text(detail.innerHTML), /Undoing changes 0 out of 4,300 0%/);
  assert.ok(buttons().length > 3 && buttons().every((tag) => / disabled/.test(tag)), 'no button acts while it runs');
  const reads = requests.length;
  const place = { outerHTML: '' };
  detail.querySelector = (selector) => (selector === '[data-edits-queue-deciding]' ? place : null);
  const listed = detail.innerHTML;
  await context.timers.pop()();
  assert.match(text(place.outerHTML), /Undoing changes 1,200 out of 4,300 28%/);
  assert.equal(detail.innerHTML, listed, 'the listed rows stay as they are');
  assert.deepEqual(requests.slice(reads).map(([, url]) => url), ['/api/musicbrainz/corrections/rows/run']);

  progress.body = { run: { ...run, checked: 4300, running: false } };
  delete detail.querySelector;
  await context.timers.pop()();
  assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, 2, 'the end reads the queue again');
  assert.doesNotMatch(text(detail.innerHTML), /Undoing changes/);
  assert.ok(buttons().some((tag) => !/ disabled/.test(tag)));
  assert.deepEqual(toasts, []);
});

test('a queue opened while a run goes shows it, and one that ended early says so', async () => {
  const run = { action: 'approve', checked: 50, total: 80, running: true, failed: false };
  const { context, detail, toasts } = queueContext({
    'GET /api/musicbrainz/corrections/rows/run': { status: 200, body: { run: { ...run, running: false, failed: true } } } });
  await context.loadUtilityEditsQueue(true);
  context.setEditsQueueDeciding(run);
  context.renderUtilityEditsQueue();
  assert.match(text(detail.innerHTML), /Approving changes/);

  await context.timers.pop()();

  assert.deepEqual(toasts, [['error', 'The change could not be saved.']]);
  assert.doesNotMatch(text(detail.innerHTML), /Approving changes/);
});

// A click target whose closest() answers the given attributes, inside the Edits Queue.
function closest(attributes, { disabled = false } = {}) {
  return {
    disabled,
    closest(selector) {
      if (selector === '.edits-queue') return {};
      if (selector.startsWith('#')) return selector.slice(1) === attributes.id ? this : null;
      const wanted = selector.split(',').map((part) => part.trim().replace(/^\[|\]$/g, ''));
      return wanted.some((name) => name in attributes) ? this : null;
    },
    getAttribute: (name) => attributes[name] ?? null,
    hasAttribute: (name) => name in attributes,
  };
}

test('an unavailable queue shows an error instead of an empty list', async () => {
  const { context, detail } = loadContext({ activeTab: 'edits-queue', responses: {
    [`GET ${QUEUE_URL}`]: { status: 503, body: {} } } });

  await context.loadUtilityEditsQueue(true);

  assert.match(detail.innerHTML, /Edits Queue unavailable/);
});

test('album details show the applied value beside the tag, and the tag editor keeps the real tags', () => {
  const context = { console, ButtonComponent };
  vm.createContext(context);
  for (const file of ['music_app/static/js/runtime/markup-format-helpers.js', 'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/album-details-components.js']) vm.runInContext(read(file), context);
  const loaders = read('music_app/static/js/runtime/utility-loaders-and-cover-lookup.js');
  const start = loaders.indexOf('function getTrackTagInitialValues(');
  vm.runInContext(`${loaders.slice(start).split(/\r?\n\}\r?\n/)[0]}\n}\nthis.getTrackTagInitialValues = getTrackTagInitialValues;`, context);
  const album = { name: 'lumor ivel', display_title: 'Lumor Ïvel', album_artist: 'fixture singer', display_artist: 'Fixture Singer' };
  const track = { title: 'tovarelimaan', display_title: 'Tovarêlimaan', artist: 'fixture singer', display_artist: 'Fixture Singer' };

  assert.equal(context.albumDisplayArtist(album), 'Fixture Singer');
  const values = context.getTrackTagInitialValues(track, album);
  assert.equal(values.title, 'tovarelimaan');
  assert.equal(values.artist, 'fixture singer');
  assert.equal(values.album_artist, 'fixture singer');
  assert.equal(values.album, 'lumor ivel');
  const table = read('music_app/static/js/runtime/tag-editor-and-optimistic-updates.js');
  // The applied value first; for another copy's file, that of the album's own song; then the row's and the tag's.
  assert.match(table, /const displayTitle = String\(track\.display_title \|\| copyCorrectedTitles\.get\(trackPath\) \|\| trackRow\?\.title\s+\|\| track\.title \|\| ''\)\.trim\(\);/);
  assert.match(table, /playbackTitle: String\(track\.title \|\| ''\)\.trim\(\),/);
});

test('the album details header shows a.k.a. titles dimmed after the title and before the year', () => {
  const context = { console, ButtonComponent };
  vm.createContext(context);
  for (const file of ['music_app/static/js/runtime/markup-format-helpers.js', 'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/gallery-main-components.js', 'music_app/static/js/runtime/album-details-components.js']) vm.runInContext(read(file), context);

  const html = context.buildAlbumDetailsHeaderHtml({ artist: 'Fixture Singer', album: 'Lumor Ïvel', year: '1974',
    alternativeTitles: ['Other Fixture Title'] });
  const plain = context.buildAlbumDetailsHeaderHtml({ artist: 'Fixture Singer', album: 'Lumor Ïvel', year: '1974', alternativeTitles: [] });

  assert.match(html, /Lumor Ïvel <span class="album-details-header__aka">\(a\.k\.a\. Other Fixture Title\)<\/span> <span aria-hidden="true">•<\/span> 1974/);
  assert.doesNotMatch(plain, /a\.k\.a\./);
});

test('the album details header shows another name the artist released the album under, dimmed after the artist', () => {
  const context = { console, ButtonComponent };
  vm.createContext(context);
  for (const file of ['music_app/static/js/runtime/markup-format-helpers.js', 'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/gallery-main-components.js', 'music_app/static/js/runtime/album-details-components.js']) vm.runInContext(read(file), context);
  const header = (artistAlternatives, layout = 'classic_bar') => context.buildAlbumDetailsHeaderHtml({
    layout, artist: 'Fixture Band', album: 'Fixture Band', year: '2006', artistAlternatives });

  assert.match(header(['Fixture Singer']),
    /Fixture Band <span class="album-details-header__aka">\[a\.k\.a\. Fixture Singer\]<\/span> <span aria-hidden="true">•<\/span> Fixture Band/);
  // Every layout names the artist with it; the album title keeps no artist note.
  assert.match(header(['Fixture Singer'], 'editorial_canvas'), /Fixture Band <span class="album-details-header__aka">\[a\.k\.a\. Fixture Singer\]/);
  assert.doesNotMatch(header([]), /a\.k\.a\./);
  assert.doesNotMatch(header(['', null]), /a\.k\.a\./);
  // Album Details takes the names from the album's release details, as it takes the title's.
  assert.match(read('music_app/static/js/runtime/tag-editor-and-optimistic-updates.js'),
    /artistAlternatives: album\.musicbrainz_release\?\.artist_alternative_names,/);
});

test('phones list the Edits Queue only for whoever may review MusicBrainz corrections', () => {
  const source = read('music_app/static/js/runtime/mobile-navigation.js');
  const start = source.indexOf('const MOBILE_UTILITY_SECTIONS');
  const end = source.indexOf('function mobileUtilitySubsectionAttribute');
  const context = { window: {} };
  vm.createContext(context);
  vm.runInContext(`${source.slice(start, end)}\nthis.sections = MOBILE_UTILITY_SECTIONS; this.allowed = mobileUtilityTabAllowed;`, context);

  assert.deepEqual({ ...context.sections['edits-queue'] }, { label: 'Edits Queue', action: 'library.metadata_matches.review' });
  assert.deepEqual(Object.keys(context.sections).slice(0, 2), ['problematic-files', 'edits-queue']);
  assert.equal(context.allowed('edits-queue', { 'library.metadata_matches.review': true }), true);
  assert.equal(context.allowed('edits-queue', { 'library.problems.read': true }), false);
});

test('albums listed only for a correction show only under the Data Correction Needed filter', () => {
  const { context } = loadContext();
  const standalone = correctionItem();
  const listed = { key: 'other', name: 'Other', problem_reasons: ['Missing year', 'Data Correction Needed'] };

  assert.equal(context.isMusicBrainzCorrectionRowShown(standalone, []), false);
  assert.equal(context.isMusicBrainzCorrectionRowShown(standalone, ['Missing year']), false);
  assert.equal(context.isMusicBrainzCorrectionRowShown(standalone, ['Data Correction Needed']), true);
  assert.equal(context.isMusicBrainzCorrectionRowShown(listed, []), true, 'a listed album keeps its row and label');
  assert.match(read('music_app/static/js/runtime/musicbrainz-corrections.js'),
    /^const MUSICBRAINZ_CORRECTION_ROWS_SHOWN_BY_DEFAULT = false;$/m);
});

test('an album listed only for a correction loads its stored rows when opened', async () => {
  const item = correctionItem({ musicbrainz_correction: { album_key: 'lumor', correction_count: 2 } });
  const { context, requests, renders } = loadContext({ items: [item], responses: {
    'GET /api/musicbrainz/corrections?album_key=lumor': { status: 200, body: { correction: {
      album_key: 'lumor', correction_count: 2, corrections: [CASE_ROW, ARTIST_ROW] } } } } });

  assert.match(context.buildMusicBrainzCorrectionProblemDetail(item), /Loading the data correction/);
  await context.loadMusicBrainzCorrectionDetail(item);

  assert.deepEqual(requests, [['GET', '/api/musicbrainz/corrections?album_key=lumor', undefined]]);
  assert.match(text(context.buildMusicBrainzCorrectionProblemDetail(item)), /Album artist Fixture Singer Fixture Band Waiting for approval/);
  assert.deepEqual(renders, ['problematic-files']);
});

test('a correction that cannot load says so', async () => {
  const item = correctionItem({ musicbrainz_correction: { album_key: 'lumor', correction_count: 2 } });
  const { context } = loadContext({ items: [item], responses: {
    'GET /api/musicbrainz/corrections?album_key=lumor': { status: 503, body: {} } } });

  await context.loadMusicBrainzCorrectionDetail(item);

  assert.match(context.buildMusicBrainzCorrectionProblemDetail(item), /Unable to load this data correction/);
});

function pageOf(offset, count, total) {
  const items = Array.from({ length: count }, (_, index) => correctionItem({
    key: `musicbrainz-correction:a${offset + index}`, name: `Album ${offset + index}`,
    musicbrainz_correction: { album_key: `a${offset + index}`, correction_count: 1, queued_at: null } }));
  return { status: 200, body: { items, total, next_offset: offset + count < total ? offset + count : null } };
}

function pagingContext(extra = {}) {
  const listed = { key: 'a1', name: 'Album 1', problem_reasons: ['Missing year', 'Data Correction Needed'],
    musicbrainz_correction: { album_key: 'a1', correction_count: 1 } };
  const f = loadContext({ items: [listed], responses: {
    'GET /api/musicbrainz/corrections/albums?offset=0&limit=100': pageOf(0, 100, 250),
    'GET /api/musicbrainz/corrections/albums?offset=100&limit=100': pageOf(100, 100, 250), ...extra } });
  f.context.state.utility.musicBrainzCorrectionAlbumCount = 250;
  f.context.state.utility.selectedProblemFilters = [];
  f.context.state.utility.problematicFilesComplete = true;
  return f;
}

test('correction-only albums are not fetched until the Data Correction Needed filter is chosen', async () => {
  const { context, requests } = pagingContext();

  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.deepEqual(requests, []);
  assert.ok(context.getProblemReasonTypes().includes(context.normalizeProblemFilterReason('Data Correction Needed')),
    'the filter is offered from the count alone');
});

test('the next page is read by key, after the last album of the page before', async () => {
  const after = '["album 100","a100"]';
  const first = pageOf(0, 100, 250);
  first.body.next_after = after;
  const { context, requests } = pagingContext({
    'GET /api/musicbrainz/corrections/albums?offset=0&limit=100': first,
    [`GET /api/musicbrainz/corrections/albums?offset=100&limit=100&after=${encodeURIComponent(after)}`]: pageOf(100, 100, 250) });
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  await context.loadNextMusicBrainzCorrectionPage();
  assert.equal(requests[1][1], `/api/musicbrainz/corrections/albums?offset=100&limit=100&after=${encodeURIComponent(after)}`);
  assert.equal(pagedKeys(context).length, 199);
});

function startReadingList(context, { background = false } = {}) {
  const { utility } = context.state;
  utility.problematicSummaryRequestToken = Number(utility.problematicSummaryRequestToken || 0) + 1;
  utility.problematicBackgroundSince = background ? utility.problematicBackgroundSince || utility.problematicSummaryRequestToken : 0;
}

function readListAgain(context, options) {
  startReadingList(context, options);
  context.state.utility.problematicListToken = context.state.utility.problematicSummaryRequestToken;
}

const pagedKeys = (context) => Array.from(context.getAllProblematicItems()
  .filter((item) => item.entity_kind === 'musicbrainz_correction'), (item) => item.key);

test('choosing the filter fetches page 1 only, and an already listed album keeps its own row', async () => {
  const { context, requests } = pagingContext();
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];

  context.syncMusicBrainzCorrectionRows();
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);

  assert.deepEqual(requests.map(([, url]) => url), ['/api/musicbrainz/corrections/albums?offset=0&limit=100']);
  const keys = pagedKeys(context);
  assert.equal(keys.length, 99, 'album a1 is listed already: 99 new rows beside it');
  assert.equal(keys.filter((key) => key.endsWith(':a1')).length, 0);
  assert.deepEqual(context.state.utility.problematicFiles.map((item) => item.key), ['a1'], 'the paged list stays its own');
});

test('correction-only rows page in while the paged Problematic Files list is still incomplete', async () => {
  const { context, requests } = pagingContext();
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];
  context.state.utility.problematicFilesComplete = false;
  context.state.utility.problematicHasMore = true;

  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);

  assert.deepEqual(requests.map(([, url]) => url), ['/api/musicbrainz/corrections/albums?offset=0&limit=100']);
  assert.equal(pagedKeys(context).length, 99);
});

test('a search reads the albums it finds from the first page, once the typing has paused, and clearing it lists all again', async () => {
  const found = { status: 200, body: { items: [pageOf(1500, 1, 1).body.items[0]], total: 250, next_offset: null } };
  const { context, requests } = pagingContext({
    'GET /api/musicbrainz/corrections/albums?offset=0&limit=100&query=album%201500': found });
  const { utility } = context.state;
  const read = async () => {
    context.syncMusicBrainzCorrectionRows();
    await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  };
  utility.selectedProblemFilters = ['Data Correction Needed'];
  await read();
  requests.length = 0;

  utility.searchQuery = 'album 15';
  utility.problematicServerSearchPendingQuery = 'typing';
  await read();
  // The list shows nothing while the typing goes on, so its end is on screen.
  context.loadMoreMusicBrainzCorrectionRows(0, 0);
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.deepEqual(requests, [], 'a keystroke reads nothing');

  utility.searchQuery = 'album 1500';
  utility.problematicServerSearchPendingQuery = '';
  await read();
  await context.loadNextMusicBrainzCorrectionPage();
  assert.deepEqual(requests.map(([, url]) => url), ['/api/musicbrainz/corrections/albums?offset=0&limit=100&query=album%201500'],
    'one read, not every page');
  assert.deepEqual(pagedKeys(context), ['musicbrainz-correction:a1500']);

  utility.searchQuery = '';
  await read();
  assert.equal(requests.at(-1)[1], '/api/musicbrainz/corrections/albums?offset=0&limit=100');
  assert.equal(pagedKeys(context).length, 99);
});

test('an answer for a search that changed meanwhile is dropped, and the new search is read', async () => {
  const { context } = pagingContext({
    'GET /api/musicbrainz/corrections/albums?offset=0&limit=100&query=nine': pageOf(9, 1, 1) });
  const { utility } = context.state;
  utility.selectedProblemFilters = ['Data Correction Needed'];
  context.syncMusicBrainzCorrectionRows();
  const first = vm.runInContext('musicBrainzCorrectionPages.loading', context);
  utility.searchQuery = 'nine';
  context.syncMusicBrainzCorrectionRows();
  await first;
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.deepEqual(pagedKeys(context), ['musicbrainz-correction:a9']);
});

test('a page of the list, appended or restarted, keeps the correction rows and fetches nothing again', async () => {
  const { context, requests } = pagingContext();
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);

  // The next list page brings album a2 with its own labelled row: it is listed once.
  context.state.utility.problematicFiles = [...context.state.utility.problematicFiles,
    { key: 'a2', name: 'Album 2', problem_reasons: ['Data Correction Needed'], musicbrainz_correction: { album_key: 'a2' } }];
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.equal(pagedKeys(context).length, 98);
  assert.equal(context.getAllProblematicItems().filter((item) => item.key.endsWith('a2')).length, 1);

  // A restarted cursor replaces the list's rows; the correction rows stay.
  context.state.utility.problematicFiles = [{ key: 'b', name: 'B', problem_reasons: [] }];
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.equal(pagedKeys(context).length, 100);
  assert.equal(requests.length, 1);
});

test('scrolling near the end fetches the next page, and not before', async () => {
  const { context, requests } = pagingContext();
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);

  context.loadMoreMusicBrainzCorrectionRows(40, 100);
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.equal(requests.length, 1);

  context.loadMoreMusicBrainzCorrectionRows(85, 100);
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.deepEqual(requests.map(([, url]) => url).at(-1), '/api/musicbrainz/corrections/albums?offset=100&limit=100');
  assert.equal(pagedKeys(context).length, 199);
});

test('a reloaded list starts again from page 1 and replaces the rows it had', async () => {
  const { context, requests } = pagingContext();
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  context.loadMoreMusicBrainzCorrectionRows(85, 100);
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);

  readListAgain(context);
  context.syncMusicBrainzCorrectionRows();
  assert.equal(pagedKeys(context).length, 199, 'the rows stay until page 1 answers');
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);

  assert.deepEqual(requests.map(([, url]) => url), ['/api/musicbrainz/corrections/albums?offset=0&limit=100',
    '/api/musicbrainz/corrections/albums?offset=100&limit=100', '/api/musicbrainz/corrections/albums?offset=0&limit=100']);
  assert.equal(pagedKeys(context).length, 99);
});

test('a background refresh reads the albums again only once the list it read has another count of them', async () => {
  const { context, requests } = pagingContext();
  const { utility } = context.state;
  utility.selectedProblemFilters = ['Data Correction Needed'];
  const drawn = async () => {
    context.syncMusicBrainzCorrectionRows();
    await vm.runInContext('musicBrainzCorrectionPages.loading', context);
    return requests.length;
  };
  // Opening Settings draws the tab before the list, and with it the count, has arrived.
  utility.musicBrainzCorrectionAlbumCount = 0;
  startReadingList(context);
  assert.equal(await drawn(), 0);
  utility.musicBrainzCorrectionAlbumCount = 250;
  utility.problematicListToken = utility.problematicSummaryRequestToken;
  assert.equal(await drawn(), 1);

  startReadingList(context, { background: true });
  assert.equal(await drawn(), 1, 'nothing is known of the count while the list is read');
  utility.problematicListToken = utility.problematicSummaryRequestToken;
  assert.equal(await drawn(), 1, 'the same count reads nothing again');

  startReadingList(context, { background: true });
  assert.equal(await drawn(), 1);
  utility.musicBrainzCorrectionAlbumCount = 249;
  utility.problematicListToken = utility.problematicSummaryRequestToken;
  assert.equal(await drawn(), 2, 'another count reads them again at once');
});

test('a page that fails is not asked for again by the render it causes, only by a reload', async () => {
  const { context, requests } = pagingContext();
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];
  let renders = 0;
  // Each answer renders the list, and a render syncs the rows (capped so a loop fails, not hangs).
  context.renderProblematicFiles = () => { renders += 1; if (renders < 5) context.syncMusicBrainzCorrectionRows(); };
  context.fetch = async (url) => { requests.push(['GET', url]); return { ok: false, status: 503, json: async () => ({}) }; };

  context.syncMusicBrainzCorrectionRows();
  for (let turn = 0; turn < 10; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests.length, 1);

  readListAgain(context);
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  assert.equal(requests.length, 2);
});

test('a later page that fails is not asked for again by the render it causes', async () => {
  const { context, requests } = pagingContext();
  context.state.utility.selectedProblemFilters = ['Data Correction Needed'];
  context.syncMusicBrainzCorrectionRows();
  await vm.runInContext('musicBrainzCorrectionPages.loading', context);
  let renders = 0;
  // The list renders each answer, and a render near its end asks for the next page (capped: a loop fails, not hangs).
  context.renderProblematicFiles = () => { renders += 1; if (renders < 5) context.loadMoreMusicBrainzCorrectionRows(99, 99); };
  context.fetch = async (url) => { requests.push(['GET', url]); return { ok: false, status: 503, json: async () => ({}) }; };

  context.loadMoreMusicBrainzCorrectionRows(99, 99);
  for (let turn = 0; turn < 10; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(requests.map(([, url]) => url).slice(1), ['/api/musicbrainz/corrections/albums?offset=100&limit=100']);
  assert.equal(pagedKeys(context).length, 99, 'the rows already shown stay');
});

test('the virtual list reports each rendered range so the next page can follow', () => {
  const source = read('music_app/static/js/runtime/problematic-files-virtual-list.js');
  assert.match(source, /if \(typeof onRangeRendered === 'function'\) onRangeRendered\(range\.end, items\.length\);/);
  assert.match(read('music_app/static/js/runtime/utility-renderers-and-actions.js'),
    /onRangeRendered: \(end, count\) => \{\s+if \(typeof loadMoreMusicBrainzCorrectionRows === 'function'\) loadMoreMusicBrainzCorrectionRows\(end, count\);/);
});

test('gallery cards show the corrected title and artist; keys and the tag fields stay on the tags', () => {
  const grid = read('music_app/static/js/runtime/virtual-artist-grid.js');

  assert.match(grid, /const displayName = album\?\.display_title \|\| album\?\.display_name \|\| album\?\.name \|\| '';/);
  assert.match(grid, /artist: album\.display_artist \|\| album\.album_artist,/);
  assert.doesNotMatch(grid, /albumKey[^\n]*display_title/);
});

// Request-capture contracts (tests/ci/bounded-interactions.json): the Edits Queue's two
// request helpers take their target at runtime; every target stays on the queue's own
// endpoints, and the request count does not grow with how many albums wait.
const { measureInteractionContract } = require('../helpers/request-capture');

function queueOf(albumCount) {
  const albums = Array.from({ length: albumCount }, (_, index) => ({ ...ALBUM, album_key: `album-${index}`, rows: [CASE_ROW] }));
  return queueContext({
    'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200,
      body: { albums: albums.slice(0, 50), next_after: albumCount > 50 ? '["album","album-49"]' : null } },
    'PUT /api/musicbrainz/corrections/settings': { status: 200, body: { settings: { auto_submit_bulks: true } } },
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 1 } },
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: albumCount } },
  });
}

test('request capture: the Edits Queue opens in one read of its corrections, with the first page of each open kind', async () => {
  const id = 'js:runtime/musicbrainz-corrections.js#readEditsQueueJson';
  await measureInteractionContract(id, {
    setup: queueOf,
    act: async ({ context, requests }, pass) => {
      const before = requests.length;
      await context.loadUtilityEditsQueue(true);
      const sent = requests.slice(before).map(([method, url]) => ({ method, url }));
      if (pass === 1) {
        assert.equal(JSON.stringify(sent.map(({ url }) => url)), JSON.stringify([QUEUE_URL]));
      }
      return { requests: sent };
    },
  });
});

test('a second row is decided while the first is on its way, and the first one\'s counts, answered last, are dropped', async () => {
  const { context, requests } = queueContext();
  await context.loadUtilityEditsQueue(true);
  const run = (code) => vm.runInContext(code, context);
  const rows = run('editsQueueListedRows()');
  const [one, two] = [rows.find((row) => row.current_value === 'sail out'), rows.find((row) => row.current_value === 'Lumor (Live)')];
  const real = context.fetch;
  const answers = [];
  const counts = [];
  context.fetch = (url, options = {}) => (options.method === 'POST' ? new Promise((resolve) => {
    requests.push(['POST', url, JSON.parse(options.body)]);
    answers.push(() => resolve({ ok: true, status: 200, json: async () => ({ decided: 1 }) }));
  }) : new Promise((resolve) => { counts.push(async (written) => {
    const answer = await real(url, options);
    resolve({ ...answer, json: async () => ({ ...await answer.json(), write_count: written }) });
  }); }));
  const state = (row) => run('editsQueueListedRows()').find((entry) => entry.id === row.id)?.state;

  const first = context.decideEditsQueueRows('undo', [one]);
  const second = context.decideEditsQueueRows('approve', [two]);
  await settleEditsQueue();
  assert.equal(answers.length, 2, 'the second is sent before the first is answered');
  const off = (row, action) => run('editsQueueRowActionOff')({ ...row, members: [row] }, action);
  assert.deepEqual([off(one, 'undo'), off(two, 'approve')], [true, true], 'each waits for its own answer');
  assert.equal(rows.filter((row) => row.id !== one.id && row.id !== two.id).some((row) => off(row, 'undo')), false, 'no other row waits');

  answers[1]();
  await settleEditsQueue();
  assert.deepEqual([state(one), state(two)], ['applied', 'approved']);
  assert.deepEqual([off(one, 'undo'), off(two, 'approve')], [true, false]);
  answers[0]();
  await settleEditsQueue();
  assert.deepEqual([state(one), state(two)], ['undone', 'approved'], 'neither answer takes the other back');

  assert.equal(counts.length, 2);
  await counts[1](7);
  await settleEditsQueue();
  await counts[0](3);
  await Promise.all([first, second]);
  assert.equal(run('editsQueue.writeCount'), 7);
  assert.equal(run('editsQueue.waiting.size'), 0);
});

test('a refused decision gives its rows back as they were and says why', async () => {
  const { context, toasts } = queueContext({ 'POST /api/musicbrainz/corrections/rows/undo': { status: 503, body: { detail: 'Not now.' } } });
  await context.loadUtilityEditsQueue(true);
  const before = vm.runInContext('JSON.stringify(editsQueueListedRows())', context);

  await context.decideEditsQueueRows('undo', [vm.runInContext('editsQueueListedRows()[0]', context)]);

  assert.deepEqual(toasts, [['error', 'Not now.']]);
  assert.equal(vm.runInContext('JSON.stringify(editsQueueListedRows())', context), before);
  assert.equal(vm.runInContext('editsQueue.waiting.size', context), 0);
});

test('a decision the server did not take shows what is stored, read again, and says so', async () => {
  const { context, toasts, requests } = queueContext({ 'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 0 } } });
  await context.loadUtilityEditsQueue(true);
  const states = () => vm.runInContext('JSON.stringify(editsQueueListedRows().map((row) => [row.id, row.state, row.section]))', context);
  const before = states();
  const reads = requests.filter(([, url]) => url === QUEUE_URL).length;

  await context.decideEditsQueueRows('approve', [vm.runInContext("editsQueueListedRows().find((row) => row.state === 'pending')", context)]);

  assert.deepEqual(toasts, [['error', 'The change could not be saved.']]);
  assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, reads + 1, 'the queue is read again');
  assert.equal(states(), before, 'no row says approved');
});

test('request capture: Edits Queue changes reach only their own endpoints, once per action', async () => {
  const id = 'js:runtime/musicbrainz-corrections.js#sendEditsQueueChange';
  await measureInteractionContract(id, {
    setup: async (albumCount) => {
      const queue = queueOf(albumCount);
      await queue.context.loadUtilityEditsQueue(true);
      return queue;
    },
    act: async ({ context, requests }, pass) => {
      const before = requests.length;
      await context.setEditsQueueAutoSubmit(true);
      await context.decideEditsQueueRows('undo', [vm.runInContext('editsQueueListedRows()[0]', context)]);
      await context.decideEditsQueueTop('approve');
      const sent = requests.slice(before).filter(([method]) => method !== 'GET').map(([method, url]) => ({ method, url }));
      if (pass === 1) {
        assert.deepEqual(sent.map(({ url }) => url), ['/api/musicbrainz/corrections/settings', '/api/musicbrainz/corrections/rows/undo',
          '/api/musicbrainz/corrections/rows/approve']);
      }
      return { requests: sent };
    },
  });
});

// Grouped and Flat views, one row per change shared by several tracks of an
// album ("all 12 tracks", "tracks 1–3"), the release as an icon link in a Source column, and no Show more.
const RELEASE_MBID = '00000000-0000-4000-8000-0000000000c2';
const titleRow = (track, from, to) => ({ field: 'title', disc_number: 1, track_number: track, current_value: from,
  proposed_value: to, kind: 'case', mode: 'auto', state: 'applied', track_title: from });
const artistRow = (track) => ({ field: 'artist', disc_number: 1, track_number: track, current_value: 'The Fixture Machine',
  proposed_value: 'Fixture Machine', kind: 'case', mode: 'auto', state: 'applied', track_title: `Song ${track}` });

function reviewFiveContext(extra = {}) {
  return queueContext({
    'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200, body: { albums: [
      { ...ALBUM, album_key: 'machine', album_title: 'Fixture Volume Two', artist_name: 'The Fixture Machine', source: 'musicbrainz',
        release_mbid: RELEASE_MBID, discogs_release_id: null, track_count: 3, rows: [artistRow(1), artistRow(2), artistRow(3)] },
      { ...ALBUM, album_key: 'night', album_title: 'Night Ferry', artist_name: 'Harbor Lights', source: 'discogs',
        release_mbid: null, discogs_release_id: 4401, track_count: 9,
        rows: [artistRow(1), artistRow(2), artistRow(3), titleRow(5, 'quay dusk', 'Quay Dusk')] }],
      next_after: '["night","night"]' } },
    ...extra });
}

test('a change shared by every track of an album is one row, a run of tracks one row, each deciding all its tracks', async () => {
  const { context, detail, requests } = reviewFiveContext({
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 3 } } });
  await context.loadUtilityEditsQueue(true);

  assert.match(text(detail.innerHTML), /The Fixture Machine Fixture Volume Two all 3 tracks Artist The Fixture Machine → Fixture Machine/);
  assert.match(text(detail.innerHTML), /Harbor Lights Night Ferry tracks 1–3 Artist The Fixture Machine → Fixture Machine/);
  assert.match(text(detail.innerHTML), /Harbor Lights Night Ferry 5 · quay dusk Title quay dusk → Quay Dusk/);
  const table = detail.innerHTML.slice(detail.innerHTML.indexOf('id="edits-queue-case"'));
  assert.equal((table.match(/data-edits-queue-row-action="undo"/g) || []).length, 3);

  const id = table.match(/data-edits-queue-row-action="undo" data-edits-queue-row-id="([^"]+)"/)[1];
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'undo',
    'data-edits-queue-row-id': id.replace(/&quot;/g, '"') }), preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));
  const post = requests.find(([method]) => method === 'POST');
  assert.deepEqual(post[2].rows.map((row) => [row.album_key, row.track_number]), [['machine', 1], ['machine', 2], ['machine', 3]]);
});

// A queue whose album has undone changes: `rows` in the case kind.
const undoneContext = (rows, decided, extra = {}) => queueContext({
  'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200, body: { albums: [
    { ...ALBUM, album_key: 'night', album_title: 'Night Ferry', artist_name: 'Harbor Lights', track_count: 9, rows }], next_after: null } },
  'POST /api/musicbrainz/corrections/rows/redo': { status: 200, body: { decided } }, ...extra });

async function clickRedo(context, html) {
  const id = html.match(/data-edits-queue-row-action="redo" data-edits-queue-row-id="([^"]+)"/)[1].replace(/&quot;/g, '"');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'redo', 'data-edits-queue-row-id': id }),
    preventDefault() {} });
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
}

test('an undone row offers Redo, which applies its change again: the row reads Applied with its Undo', async () => {
  const undone = { ...titleRow(5, 'quay dusk', 'Quay Dusk'), state: 'undone' };
  const { context, detail, requests } = undoneContext([undone, titleRow(6, 'slow tide', 'Slow Tide')], 1);
  await context.loadUtilityEditsQueue(true);
  const row = shownRow(detail.innerHTML, 'quay dusk');
  assert.match(row, /ui-status-badge[^>]*>Undone<[\s\S]*data-edits-queue-row-action="redo"[^>]*>[\s\S]*?Redo/);
  assert.doesNotMatch(row, /data-edits-queue-row-action="undo"/);

  await clickRedo(context, row);

  const posts = requests.filter(([method]) => method === 'POST');
  assert.deepEqual(posts, [['POST', '/api/musicbrainz/corrections/rows/redo', { section: 'applied', rows: [picked(undone, 'night')] }]]);
  assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, 1, 'the list stays where it is: only its counts are read again');
  const after = shownRow(detail.innerHTML, 'quay dusk');
  assert.match(after, /ui-status-badge[^>]*>Applied<[\s\S]*data-edits-queue-row-action="undo"/);
  assert.doesNotMatch(after, /edits-queue-row--undone|action="redo"/);
});

test('Redo takes one field of an album back, and a title with its edition', async () => {
  const field = (name, from, to, state) => ({ ...titleRow(0, from, to), field: name, disc_number: 0, state });
  const { context, detail, requests } = undoneContext([field('album', 'night ferry', 'Night Ferry', 'undone'),
    field('edition', '', 'Deluxe', 'undone'), field('year', '1998', '1997', 'undone'),
    { ...titleRow(5, 'quay dusk', 'Quay Dusk'), state: 'undone' }], 2);
  await context.loadUtilityEditsQueue(true);

  await clickRedo(context, shownRow(detail.innerHTML, 'night ferry'));

  const [, , body] = requests.find(([method]) => method === 'POST');
  assert.deepEqual(body.rows.map((row) => row.field).sort(), ['album', 'edition']);
});

test('a change that is no longer suggested says so on Redo, and the queue is read again', async () => {
  const { context, detail, requests, toasts } = undoneContext([{ ...titleRow(5, 'quay dusk', 'Quay Dusk'), state: 'undone' }], 0);
  await context.loadUtilityEditsQueue(true);

  await clickRedo(context, detail.innerHTML);

  assert.ok(toasts.some(([tone, message]) => tone === 'info' && message === 'This change is no longer suggested, nothing to redo.'));
  assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, 2);
});

// Undone changes that needed approval, listed among the applied ones as the filter lists them, over a kind of `waiting`
// albums already in the other section: Redo stores them there again.
const reviewAlbum = (key, title, rows) => ({ ...ALBUM, album_key: key, album_title: title, sort_title: title.toLowerCase(), rows });
const waitingRow = (track, state, field = 'title') => ({ ...titleRow(track, `song ${track}`, `Song ${track}`), field, kind: 'track_title', mode: 'review', state });
const redonePlaceUrl = (title, key) => `/api/musicbrainz/corrections/edits/track_title?section=review&after=${encodeURIComponent(JSON.stringify([title, key]))}&limit=1`;
async function redoneAmong({ waiting = [], undone, nextAfter = null, redo = () => true, routes = {}, decided = 1 }) {
  const kinds = (count) => (count ? [{ kind: 'track_title', albums: count, rows: count }] : []);
  const counts = { section: 'all', write_count: 7, settings: APPLIED.settings, sections: { review: { kinds: kinds(waiting.length + 1), pages: {} }, applied: { kinds: [], pages: {} } } };
  const { context, requests } = queueContext({
    [`GET ${QUEUE_URL}`]: { status: 200, body: { ...counts, sections: {
      review: { kinds: kinds(waiting.length), pages: waiting.length ? { track_title: { albums: waiting, next_after: nextAfter } } : {} },
      applied: { kinds: kinds(undone.length), pages: { track_title: { albums: undone, next_after: null } } } } } },
    [`GET ${countsOnlyUrl('all', ['track_title'])}`]: { status: 200, body: counts },
    'POST /api/musicbrainz/corrections/rows/redo': { status: 200, body: { decided } }, ...routes });
  await context.loadUtilityEditsQueue(true);
  requests.length = 0;
  context.redoes = redo;
  await context.decideEditsQueueRows('redo', vm.runInContext("editsQueue.pages['applied:track_title'].rows.filter((row) => redoes(row))", context));
  const page = (section) => JSON.parse(vm.runInContext(`JSON.stringify((editsQueue.pages['${section}:track_title']?.rows || []).map((row) => [row.album_key, row.track_number, row.state, row.section]))`, context));
  return { context, requests, page };
}

test('a redone change that needed approval waits approved in its own place at once: one read of the counts, none of the queue', async () => {
  const { requests, page } = await redoneAmong({
    waiting: [reviewAlbum('amber', 'Amber', [waitingRow(1, 'pending')]), reviewAlbum('harbour', 'Harbour', [waitingRow(1, 'pending'), waitingRow(3, 'pending')]),
      reviewAlbum('tide', 'Tide', [waitingRow(1, 'pending')])],
    undone: [reviewAlbum('harbour', 'Harbour', [waitingRow(2, 'undone')])] });

  assert.deepEqual(page('review'), [['amber', 1, 'pending', 'review'], ['harbour', 1, 'pending', 'review'], ['harbour', 2, 'approved', 'review'],
    ['harbour', 3, 'pending', 'review'], ['tide', 1, 'pending', 'review']]);
  assert.deepEqual(page('applied'), []);
  assert.deepEqual(requests.map(([method, url]) => `${method} ${url}`), ['POST /api/musicbrainz/corrections/rows/redo',
    `GET ${countsOnlyUrl('all', ['track_title'])}`], 'the queue is not read again');
});

test('a redone change goes before the album the server lists next, whatever the letters: one small read beside the decision', async () => {
  // By the letters' codes "\u00e9t\u00e9" would come after "zulu"; the server's language rules list it before.
  const place = redonePlaceUrl('\u00e9t\u00e9', 'ete');
  const { requests, page } = await redoneAmong({
    waiting: [reviewAlbum('amber', 'Amber', [waitingRow(1, 'pending')]), reviewAlbum('zulu', 'Zulu', [waitingRow(1, 'pending')])],
    undone: [reviewAlbum('ete', '\u00c9t\u00e9', [waitingRow(1, 'undone')])],
    routes: { [`GET ${place}`]: { status: 200, body: { albums: [reviewAlbum('zulu', 'Zulu', [waitingRow(1, 'pending')])], next_after: null } } } });

  assert.deepEqual(page('review').map(([key]) => key), ['amber', 'ete', 'zulu']);
  assert.deepEqual(requests.map(([method, url]) => `${method} ${url}`).sort(), ['POST /api/musicbrainz/corrections/rows/redo', `GET ${place}`,
    `GET ${countsOnlyUrl('all', ['track_title'])}`].sort(), 'the queue is not read again');
});

for (const [name, given] of [
  ['of several albums', { undone: ['harbour', 'tide'].map((key) => reviewAlbum(key, key, [waitingRow(1, 'undone')])), decided: 2 }],
  ['whose place cannot be read', { undone: [reviewAlbum('harbour', 'Harbour', [waitingRow(1, 'undone')])],
    routes: { [`GET ${redonePlaceUrl('harbour', 'harbour')}`]: { status: 503, body: { detail: 'Unavailable.' } } } }]]) {
  test(`redone changes ${name} are listed by reading the queue again, never in a guessed place`, async () => {
    const { requests } = await redoneAmong({ waiting: [reviewAlbum('amber', 'Amber', [waitingRow(1, 'pending')])], ...given });
    assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, 1);
  });
}

test('the first change of its kind that is redone opens the kind in the waiting section, and the others stay undone', async () => {
  const { requests, page, context } = await redoneAmong({ undone: [reviewAlbum('harbour', 'Harbour', [waitingRow(1, 'undone'), waitingRow(2, 'undone')])],
    redo: (row) => row.track_number === 2 });

  assert.deepEqual(page('review'), [['harbour', 2, 'approved', 'review']]);
  assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, 0);
  assert.equal(vm.runInContext("editsQueue.kinds.filter((group) => group.kind === 'track_title').length", context), 1, 'one kind, listed once');
});

test('a redone split waits for its own dialog again', async () => {
  const { page } = await redoneAmong({ undone: [reviewAlbum('harbour', 'Harbour', [waitingRow(1, 'undone', 'split')])] });
  assert.deepEqual(page('review'), [['harbour', 1, 'pending', 'review']]);
});

test('a redone change whose album lies after the rows read so far stays listed, once, when a later page brings it', async () => {
  const later = `GET /api/musicbrainz/corrections/edits/track_title?section=review&after=${encodeURIComponent('["amber","amber"]')}&limit=50`;
  const { context, page } = await redoneAmong({ waiting: [reviewAlbum('amber', 'Amber', [waitingRow(1, 'pending')])], nextAfter: '["amber","amber"]',
    undone: [reviewAlbum('tide', 'Tide', [waitingRow(1, 'undone')])] });
  assert.deepEqual(page('review').map(([key]) => key), ['amber', 'tide']);

  const answer = context.fetch;
  context.fetch = (url, options) => (`GET ${url}` === later ? Promise.resolve({ ok: true, status: 200, json: async () => ({ next_after: null,
    albums: [reviewAlbum('harbour', 'Harbour', [waitingRow(1, 'pending')]), reviewAlbum('tide', 'Tide', [waitingRow(1, 'approved')])] }) }) : answer(url, options));
  await context.loadEditsQueueKindMore('track_title');
  assert.deepEqual(page('review').map(([key]) => key).sort(), ['amber', 'harbour', 'tide']);
});

test('Redo is off without the review capability, and for a CUE sheet where files may not be written', async () => {
  const button = (context, row) => context.buildEditsQueueRowActionsHtml(row).match(/<button[^>]*data-edits-queue-row-action="redo"[^>]*>/)[0];
  const row = { ...titleRow(5, 'quay dusk', 'Quay Dusk'), state: 'undone', id: 'x' };
  const cue = { ...row, kind: 'one_file_cue', field: 'cue' };
  assert.doesNotMatch(button(loadContext().context, row), / disabled/);
  assert.match(button(loadContext({ owner: false }).context, row), / disabled/);
  assert.match(button(loadContext().context, cue), / disabled/);
  assert.doesNotMatch(button(loadContext({ allowed: ['library.files.edit_tags'] }).context, cue), / disabled/);
});

const WRITTEN_ROW = { ...titleRow(5, 'quay dusk', 'Quay Dusk'), section: 'applied', state: 'written', undo_ref: 'tags:12', id: 'w' };

test('each state of a tag row has its own buttons, with no word for what they tell, and says what the app shows and the file holds', () => {
  const { context } = loadContext({ allowed: ['library.files.edit_tags'] });
  const row = (changes) => ({ ...WRITTEN_ROW, undo_ref: undefined, ...changes });
  const shown = (given) => [text(context.buildEditsQueueRowActionsHtml(given)).trim(), context.editsQueueWhereText(given)];
  assert.deepEqual(shown(row({ state: 'applied' })), ['Applied Undo', 'App: new · File: old']);
  assert.deepEqual(shown(row({ state: 'applied', to_write: true })), ['Applied Undo', 'App: new · File: at the next write']);
  assert.deepEqual(shown(row({ state: 'pending', section: 'review', shown: true })), ['Approve Undo', 'App: new · File: old']);
  assert.deepEqual(shown(row({ state: 'pending', section: 'review', shown: false })), ['Approve Undo', 'App: old · File: old']);
  assert.deepEqual(shown(row({ state: 'approved', section: 'review', to_write: true })), ['Approve Undo', 'App: new · File: at the next write']);
  assert.deepEqual(shown(WRITTEN_ROW), ['Undo write Undo', 'App: new · File: new']);
  assert.deepEqual(shown(row({ state: 'undone' })), ['Undone Redo', 'App: old · File: old']);
  const pressed = (state) => context.buildEditsQueueRowActionsHtml(row({ state, section: 'review' })).match(/aria-pressed="(\w+)"/)[1];
  assert.deepEqual([pressed('pending'), pressed('approved')], ['false', 'true']);
  assert.match(context.buildEditsQueueRowActionsHtml(WRITTEN_ROW), /aria-label="Undo write: this change is written to its file"/);
  // A written sheet has its Undo alone, and says it is applied.
  assert.equal(shown(row({ state: 'written' }))[0], 'Applied Undo');
  // A change of files, a loose track and a save on its way say nothing of the two.
  for (const other of [{ field: 'folder' }, { kind: 'broken_file' }, { kind: 'track_order' }, { kind: 'loose_track' }, { save_id: 's' }]) {
    assert.equal(context.editsQueueWhereText(row({ state: 'applied', ...other })), '');
  }
  const off = loadContext().context.buildEditsQueueRowActionsHtml(WRITTEN_ROW);
  assert.equal((off.match(/<button[^>]* disabled/g) || []).length, 2, 'both write files: off where that is not allowed');
});

const HISTORY_UNDO = 'POST /api/musicbrainz/corrections/history/undo';

test('where the library only shows its corrections, a redone automatic change is written by nothing, and an approved one is', () => {
  const { context } = loadContext();
  const row = { ...titleRow(5, 'quay dusk', 'Quay Dusk'), state: 'undone', section: 'applied' };
  assert.equal(context.editsQueueWhereText(context.editsQueueDecidedRow(row, 'redo')), 'App: new · File: old');
  assert.equal(context.editsQueueWhereText(context.editsQueueDecidedRow({ ...row, state: 'pending', section: 'review', held: true }, 'approve')),
    'App: new · File: at the next write');
  assert.equal(context.editsQueueWhereText(context.editsQueueDecidedRow({ ...row, mode: 'review', shown_only: true }, 'redo')), 'App: new · File: old');
});

test('an album renamed by a press stands where it stood in the Flat view', async () => {
  const album = (key, title) => ({ ...ALBUM, album_key: key, album_title: title, sort_title: title, rows: [
    { ...titleRow(0, title, `Zither ${title}`), field: 'album', track_title: null, state: 'undone' }] });
  const { context } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED, kinds: [{ kind: 'case', albums: 2, rows: 2 }] } },
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW, kinds: [], pages: {} } },
    'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200, body: { albums: [album('amber', 'amber'), album('harbour', 'harbour')], next_after: null } },
    'POST /api/musicbrainz/corrections/rows/redo': { status: 200, body: { decided: 1 } } });
  await context.loadUtilityEditsQueue(true);
  const listed = () => Array.from(context.editsQueueFlatRows(), (row) => row.album_title);
  assert.deepEqual(listed(), ['amber', 'harbour']);
  await context.decideEditsQueueRows('redo', [context.editsQueueFlatRows()[0]]);
  assert.deepEqual(listed(), ['Zither amber', 'harbour']);
});

// One table for the page right after a press and for each fresh read of the queue (tests/py/edits_queue_presses.py).
const PRESSES = JSON.parse(read('tests/fixtures/edits-queue-row-after-each-press.json'));
for (const [presses, mode] of [['automatic', 'auto'], ['written_undone', 'auto'], ['waiting', 'review']]) {
  for (const [field, name] of [['title', 'track_title'], ['album', 'album_title'], ['album_artist', 'artist_name']]) {
    test(`right after each press a row of the ${name} says what a fresh read of the queue says (${presses})`, async () => {
      const steps = PRESSES[presses];
      const named = (value) => (value === 'new' ? 'Quay Dusk' : 'quay dusk');
      const { state, section } = steps[0].row;
      const change = { ...titleRow(field === 'title' ? 5 : 0, 'quay dusk', 'Quay Dusk'), field, mode, state,
        track_title: field === 'title' ? named(steps[0].row.named) : null, ...(state === 'written' ? { undo_ref: 'tags:12' } : {}) };
      // A second change of the same song or album is named with it; one of another album is not.
      const beside = { ...change, field: field === 'title' ? 'artist' : 'year', current_value: 'a', proposed_value: 'b', state: 'applied', undo_ref: undefined };
      const album = { ...ALBUM, album_key: 'night', sort_title: 'night', ...(field === 'title' ? {} : { [name]: named(steps[0].row.named) }) };
      const kinds = [{ kind: 'case', albums: 2, rows: 3 }];
      const pages = { case: { albums: [{ ...album, rows: [change, beside] }, { ...ALBUM, album_key: 'other', sort_title: 'other', [name]: 'quay dusk',
        rows: [{ ...beside, ...(field === 'title' ? { track_title: 'quay dusk' } : {}) }] }], next_after: null } };
      const sections = { review: { kinds: [], pages: {} }, applied: { kinds: [], pages: {} }, [section]: { kinds, pages } };
      // "Write in tags": Write to files writes the automatic changes too.
      const answers = { section: 'all', write_count: 0, settings: APPLIED.settings, sections,
        choices: [{ key: 'to_write', label: 'To be written', states: ['state_applied', 'state_chosen'] }] };
      const { context } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: answers },
        [HISTORY_UNDO]: { status: 200, body: { undone: true } },
        ...Object.fromEntries(['approve', 'unapprove', 'undo', 'redo'].map((action) => [`POST /api/musicbrainz/corrections/rows/${action}`, { status: 200, body: { decided: 1 } }])) },
      { allowed: ['library.files.edit_tags'] });
      context.historyUndoStates = () => ({});
      // Only the counts are read after a press: they say nothing of a row.
      const answer = context.fetch;
      context.fetch = (url, options) => (String(url).includes('collapsed=') ? answer(QUEUE_URL, options).then((response) => ({ ...response,
        json: async () => ({ ...answers, sections: { review: { kinds, pages: {} }, applied: { kinds, pages: {} } } }) })) : answer(url, options));
      await context.loadUtilityEditsQueue(true);
      const rows = () => context.editsQueueListedRows().filter((row) => row.album_key === 'night');
      const pressed = () => rows().find((row) => row.field === field);
      const says = (row) => {
        const [, app, file] = context.editsQueueWhereText(row).match(/^App: (.+) · File: (.+)$/);
        return { state: row.state, section: row.section, app, file, named: row[name] === 'Quay Dusk' ? 'new' : 'old' };
      };
      for (const { press, row: expected } of steps) {
        // An album's own written title goes back with its album's key: the queue is read again for it.
        if (press && pressed().state === 'written' && field !== 'title') await context.showEditsQueueWritesUndone([pressed()], press === 'undo-write', undefined, false);
        else if (press && pressed().state === 'written') await context.undoEditsQueueWrites([pressed()], press === 'undo-write');
        else if (press) await context.decideEditsQueueRows(press, [pressed()]);
        assert.deepEqual(says(pressed()), expected, String(press));
        assert.equal(rows().find((row) => row.field === beside.field)[name], named(expected.named), `beside it, after ${press}`);
        assert.equal(context.editsQueueListedRows().find((row) => row.album_key === 'other')[name], 'quay dusk', 'another album keeps its names');
      }
    });
  }
}

function writtenQueue(answer, routes = {}) {
  const written = (track, ref) => ({ ...titleRow(track, `quay ${track}`, `Quay ${track}`), state: 'written', undo_ref: ref });
  const queue = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED, kinds: [{ kind: 'case', albums: 2, rows: 4 }] } },
    'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200, body: { albums: [
      { ...ALBUM, album_key: 'night', rows: [written(1, 'tags:12'), written(2, 'tags:12'), titleRow(3, 'quay 3', 'Quay 3')] },
      { ...ALBUM, album_key: 'day', rows: [written(1, 'tags:13')] }], next_after: null } },
    [HISTORY_UNDO]: answer, ...routes }, { allowed: ['library.files.edit_tags'] });
  queue.context.historyUndoStates = () => ({});
  queue.sent = () => queue.requests.filter(([method, path]) => `${method} ${path}` === HISTORY_UNDO).map(([, , body]) => body);
  queue.settle = async () => { for (let turn = 0; turn < 12; turn += 1) await new Promise((resolve) => setImmediate(resolve)); };
  return queue;
}

test('Undo write and Undo of a written row send that row alone to its write\'s undo, and the row changes in place', async () => {
  for (const [action, held, state] of [['undo-write', true, 'pending'], ['undo', undefined, 'undone']]) {
    // Held, the change is counted among those waiting from then on.
    const counts = { section: 'all', write_count: 0, settings: APPLIED.settings, sections: {
      review: { kinds: [...REVIEW.kinds, { kind: 'case', albums: 1, rows: 1 }], pages: {} },
      applied: { kinds: [{ kind: 'case', albums: 2, rows: 3 }], pages: {} } } };
    const kinds = ['album_artist_renamed', 'case', 'edition_suffix', 'whole_album'];
    const { context, requests, sent, settle } = writtenQueue({ status: 200, body: { undone: true } },
      held ? { [`GET ${countsOnlyUrl('all', kinds)}`]: { status: 200, body: counts } } : {});
    await context.loadUtilityEditsQueue(true);
    const row = context.editsQueueShownListedRows().find((entry) => entry.undo_ref === 'tags:12' && entry.track_number === 2);
    requests.length = 0;
    context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': action,
      'data-edits-queue-row-id': row.id }), preventDefault() {} });
    await settle();
    const [body] = sent();
    assert.equal(sent().length, 1);
    assert.deepEqual([body.undo_ref, body.held, body.rows.map((entry) => entry.track_number)], ['tags:12', held, [2]]);
    assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, 0, 'the queue is not read again');
    const now = context.editsQueueListedRows().filter((entry) => entry.album_key === 'night' && entry.track_number === 2);
    assert.deepEqual(Array.from(now, (entry) => [entry.state, entry.section, entry.undo_ref, entry.id.startsWith('written:')]),
      [[state, held ? 'review' : 'applied', undefined, false]]);
    assert.equal(context.editsQueueWhereText(now[0]), held ? 'App: new \u00b7 File: old' : 'App: old \u00b7 File: old');
  }
});

test('Undo write goes before the album the server lists next: one small read beside it, one of the counts, none of the queue', async () => {
  const written = { ...waitingRow(1, 'written'), undo_ref: 'tags:12' };
  const place = redonePlaceUrl('harbour', 'harbour');
  for (const [undo, held, kept, applied] of [[true, true, ['amber', 'harbour', 'zulu'], []], [false, undefined, ['amber', 'zulu'], ['harbour']]]) {
    const { context, requests, page } = await redoneAmong({ redo: () => false,
      waiting: [reviewAlbum('amber', 'Amber', [waitingRow(1, 'pending')]), reviewAlbum('zulu', 'Zulu', [waitingRow(1, 'pending')])],
      undone: [reviewAlbum('harbour', 'Harbour', [written])],
      routes: { [`GET ${place}`]: { status: 200, body: { albums: [reviewAlbum('zulu', 'Zulu', [waitingRow(1, 'pending')])], next_after: null } },
        [HISTORY_UNDO]: { status: 200, body: { undone: true } } } });
    context.historyUndoStates = () => ({});
    requests.length = 0;
    await context.undoEditsQueueWrites(context.editsQueueListedRows().filter((row) => row.undo_ref), held);
    assert.deepEqual(page('review').map(([key]) => key), kept);
    assert.deepEqual(page('applied').map(([key]) => key), applied, 'one undone that needed approval keeps its place until the queue is read again');
    assert.deepEqual(requests.map(([method, url]) => `${method} ${url}`).sort(), [HISTORY_UNDO, ...(undo ? [`GET ${place}`] : []),
      `GET ${countsOnlyUrl('all', ['track_title'])}`].sort());
  }
});

test('an undone write that gives its album another name, or its song another number, reads the queue again', async () => {
  for (const field of ['album', 'edition', 'album_artist', 'year', 'disc_number', 'track_number']) {
    const { context, requests } = await redoneAmong({ redo: () => false,
      undone: [reviewAlbum('harbour', 'Harbour', [{ ...waitingRow(1, 'written', field), undo_ref: 'tags:12' }])],
      routes: { [HISTORY_UNDO]: { status: 200, body: { undone: true } } } });
    context.historyUndoStates = () => ({});
    requests.length = 0;
    await context.undoEditsQueueWrites(context.editsQueueListedRows().filter((row) => row.undo_ref), false);
    assert.equal(requests.filter(([, url]) => url === QUEUE_URL).length, 1, field);
  }
});

test('a tag changed again since is put back only on the answer to its question', async () => {
  for (const agreed of [true, false]) {
    const { context, sent, settle } = writtenQueue({ status: 200, body: { ask: { questions: [{ label: 'Title', message: 'Changed since.' }], token: 'a'.repeat(64) } } });
    const asked = [];
    context.askHistoryUndo = async (ref, questions) => { asked.push([ref, questions.length]); return agreed && asked.length < 2; };
    await context.loadUtilityEditsQueue(true);
    const row = context.editsQueueShownListedRows().find((entry) => entry.undo_ref === 'tags:13');
    context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'undo-write',
      'data-edits-queue-row-id': row.id }), preventDefault() {} });
    await settle();
    assert.deepEqual(sent().map((body) => body.confirm), agreed ? [undefined, 'a'.repeat(64)] : [undefined]);
    assert.deepEqual(asked[0], ['tags:13', 1]);
  }
});

test('a selection\'s Undo write takes its written rows alone, one request for each write', async () => {
  const { context, sent, settle } = writtenQueue({ status: 200, body: { undone: true } });
  await context.loadUtilityEditsQueue(true);
  assert.doesNotMatch(text(context.buildEditsQueueTopActionsHtml()), /Undo write/, 'only a selection has it');
  const rows = context.editsQueueShownListedRows().filter((row) => row.section === 'applied');
  assert.equal(rows.length, 4);
  vm.runInContext('editsQueue', context).selected = new Set(rows.map((row) => row.id));
  assert.match(text(context.buildEditsQueueTopActionsHtml()), /Undo selected \(4\) Undo write \(3\)/);
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-top-action': 'undo-write' }), preventDefault() {} });
  await settle();
  assert.deepEqual(sent().map((body) => [body.undo_ref, body.held, body.rows.length]), [['tags:12', true, 2], ['tags:13', true, 1]]);
});

test('the Source column links each release by its service icon alone, and no row names its source in text', async () => {
  const { context, detail } = reviewFiveContext();
  await context.loadUtilityEditsQueue(true);

  assert.match(detail.innerHTML, new RegExp(`ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz.org/release/${RELEASE_MBID}"`));
  assert.match(detail.innerHTML, /ui-external-link--discogs ui-external-link--icon-only" href="https:\/\/www\.discogs\.com\/release\/4401"/);
  const tables = detail.innerHTML.slice(detail.innerHTML.indexOf('edits-queue-tables'));
  assert.doesNotMatch(text(tables), /MusicBrainz|Discogs/, 'the service is named only by the icon\'s label and tooltip');
});

test('Grouped and Flat views: Flat lists every change in one table, without kind headers', async () => {
  const { context, detail } = reviewFiveContext();
  await context.loadUtilityEditsQueue(true);
  assert.match(detail.innerHTML, /data-edits-queue-view="grouped" aria-pressed="true">Grouped/);
  assert.match(text(detail.innerHTML), /Case only/);

  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-view': 'flat' }), preventDefault() {} });
  assert.match(detail.innerHTML, /data-edits-queue-view="flat" aria-pressed="true">Flat/);
  assert.doesNotMatch(text(detail.innerHTML), /Case only/);
  assert.match(text(detail.innerHTML), /5 changes/, 'the three automatic rows and the two waiting');
  assert.equal((detail.innerHTML.match(/<table|role="table"/g) || []).length <= 1, true);
});

test('a kind reads its next page once at a time, with no Show more', async () => {
  const { context, detail, requests } = reviewFiveContext({
    'GET /api/musicbrainz/corrections/edits/case?section=applied&after=%5B%22night%22%2C%22night%22%5D&limit=50': { status: 200,
      body: { albums: [], next_after: null } } });
  await context.loadUtilityEditsQueue(true);
  assert.doesNotMatch(text(detail.innerHTML), /Show more/);

  await Promise.all([context.loadEditsQueueKindMore('case'), context.loadEditsQueueKindMore('case')]);
  await context.loadEditsQueueKindMore('case');
  assert.equal(requests.filter(([, url]) => url.includes('after=')).length, 1, 'none is left after the last page');
});

test('a collapsed kind waits: the queue\'s read leaves out its rows, and opening it reads its first page once', async () => {
  const { context, detail, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW, kinds: [] } },
    'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200,
      body: { albums: [{ ...ALBUM, album_key: 'sample', album_title: 'The Sample', rows: [CASE_ROW] }], next_after: null } } });
  context.toggleEditsQueueKind('case', false);
  await context.loadUtilityEditsQueue(true);

  assert.equal(JSON.stringify(requests.map(([, url]) => url)), JSON.stringify([countsOnlyUrl('all', ['case'])]));
  assert.match(detail.innerHTML, /<details(?![^>]* open)[^>]*data-edits-queue-kind-group="case"[^>]*><summary[^>]*aria-expanded="false"/);
  assert.doesNotMatch(text(detail.innerHTML), /The Sample/);

  await Promise.all([context.toggleEditsQueueKind('case', true), context.toggleEditsQueueKind('case', true)]);
  await vm.runInContext("editsQueue.pageReads.get('applied:case')", context);
  assert.equal(JSON.stringify(requests.slice(1).map(([, url]) => url)), JSON.stringify(['/api/musicbrainz/corrections/edits/case?section=applied&limit=50']));
  assert.match(text(detail.innerHTML), /The Sample 1 Title sail out → Sail Out/);
  context.toggleEditsQueueKind('case', true);
  assert.equal(requests.length, 2, 'a kind already read is not read again');
});

test('Flat lists changes by album and track, so a track\'s title and credit rows sit together, each its own row', async () => {
  const feat = (field, from, to, kind) => ({ field, disc_number: 1, track_number: 4, current_value: from, proposed_value: to,
    kind, mode: 'review', state: 'pending', track_title: 'Ice Sample (feat. Aubrey Example)' });
  const { context, detail } = queueContext({
    'GET /api/musicbrainz/corrections/edits/edition_suffix?section=review&limit=50': { status: 200, body: { albums: [
      { ...ALBUM, album_key: 'juke', album_title: 'Jukebox Covers', artist_name: 'Fixture Jukebox',
        rows: [feat('title', 'Ice Sample (feat. Aubrey Example)', 'Ice Sample', 'edition_suffix')] }], next_after: null } },
    'GET /api/musicbrainz/corrections/edits/album_artist_renamed?section=review&limit=50': { status: 200, body: { albums: [
      { ...ALBUM, album_key: 'juke', album_title: 'Jukebox Covers', artist_name: 'Fixture Jukebox',
        rows: [feat('artist', 'Fixture Jukebox', 'Fixture Jukebox feat. Aubrey Example', 'album_artist_renamed')] }], next_after: null } },
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED, kinds: [] } } });
  vm.runInContext("editsQueue.view = 'flat'", context);
  await context.loadUtilityEditsQueue(true);

  assert.match(text(detail.innerHTML), /2 changes .*Artist Fixture Jukebox → Fixture Jukebox feat\. Aubrey Example.* Approve Undo .*Title Ice Sample \(feat\. Aubrey Example\) → Ice Sample.* Approve Undo$/);
  assert.equal((detail.innerHTML.match(/data-edits-queue-row-action="approve"/g) || []).length, 2, 'each row its own Approve');
  assert.doesNotMatch(text(detail.innerHTML), /Approve both|With the title above/);
});

// Go to Edits Queue (a Problematic Files change): the queue opens at the change's row, named as Approve names it
// (its album and change) with its kind.
const SAMPLE_PAGE_URL = '/api/musicbrainz/corrections/edits/case?section=applied&after=%5B%22lumor%22%2C%22lumor%22%5D&limit=50';

function openedAtRowContext(extra = {}) {
  const found = { classList: new Set(), style: { setProperty() {}, removeProperty() {} } };
  const row = { classList: { add: (name) => found.classList.add(name), remove: (name) => found.classList.delete(name),
    contains: (name) => found.classList.has(name) }, style: found.style, isConnected: true, parentElement: null };
  const setup = queueContext(extra);
  const { context, detail } = setup;
  const timers = [];
  Object.assign(context, {
    setUtilityActiveTab: (tab) => { context.state.utility.activeTab = tab; },
    openUtilityModal: () => { void context.loadUtilityEditsQueue(true); },
    scheduleBrowserTimeout: (run, delay) => timers.push([run, delay]),
  });
  detail.querySelector = (selector) => {
    const id = vm.runInContext('editsQueue.found?.id', context);
    return id && selector === `[data-edits-queue-row="${context.cssEscape(id)}"]` ? row : null;
  };
  return { ...setup, found, timers };
}

const settled = async (context) => {
  for (let turn = 0; turn < 20; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  await vm.runInContext('editsQueue.finding', context);
};

test('Go to Edits Queue reads the row\'s kind a page at a time only through its album, then the row blinks twice', async () => {
  const { context, requests, found, timers } = openedAtRowContext({
    [`GET ${SAMPLE_PAGE_URL}&through=sample`]: { status: 200, body: { albums: [{ ...ALBUM, album_key: 'sample',
      album_title: 'The Sample', rows: [CASE_ROW] }], next_after: '["sample","sample"]', reached: true } } });

  context.openEditsQueueRow({ ...picked(CASE_ROW, 'sample'), kind: 'case' });
  await settled(context);

  assert.deepEqual(requests.map(([, url]) => url).filter((url) => url.includes('/edits/')), [`${SAMPLE_PAGE_URL}&through=sample`],
    'one page read through the album, and none past it though more follow');
  const shown = vm.runInContext("editsQueueShownListedRows().find((row) => row.album_key === 'sample')", context);
  assert.equal(vm.runInContext('editsQueue.found.id', context), shown.id);
  assert.ok(found.classList.has('album-track-table__row--found'), 'the found row blinks as a found Loose Track does');
  assert.equal(vm.runInContext('editsQueue.target', context), null);
  const [end, delay] = timers[timers.length - 1];
  assert.ok(delay >= 2400, 'two 1.2 s blinks, never cut short');
  end();
  assert.equal(found.classList.has('album-track-table__row--found'), false, 'then the row goes plain');
});

test('Go to Edits Queue at a row already shown reads no page; a collapsed kind opens for it', async () => {
  const { context, requests, found } = openedAtRowContext();
  context.toggleEditsQueueKind('case', false);

  context.openEditsQueueRow({ ...picked(CASE_ROW), kind: 'case' });
  await settled(context);

  assert.deepEqual(requests.map(([, url]) => url), [QUEUE_URL]);
  assert.ok(found.classList.has('album-track-table__row--found'));
});

test('Go to Edits Queue at a row no longer queued stops at the page its album would be on, and nothing blinks', async () => {
  const { context, requests, found } = openedAtRowContext({
    [`GET ${SAMPLE_PAGE_URL}&through=gone`]: { status: 200, body: { albums: [{ ...ALBUM, album_key: 'sample',
      album_title: 'The Sample', rows: [CASE_ROW] }], next_after: '["sample","sample"]', reached: true } } });

  context.openEditsQueueRow({ ...picked(CASE_ROW, 'gone'), kind: 'case' });
  await settled(context);

  assert.equal(requests.filter(([, url]) => url.includes('/edits/')).length, 1, 'no read past where the album would be');
  assert.equal(vm.runInContext('editsQueue.found', context), null);
  assert.equal(found.classList.size, 0);
  assert.equal(vm.runInContext('editsQueue.target', context), null);
});

const FOLDER_ROW = { field: 'folder', disc_number: 1, track_number: 7, current_value: 'shared', proposed_value: '1:7',
  kind: 'release_folder', mode: 'review', state: 'pending', track_title: 'Lantern Song', local_track_id: 41,
  move_parent: null, move_folder: null, move_folder_custom: null };
const FOUND_ALBUM = { ...ALBUM, album_key: 'northern', album_title: 'Northern Tales', artist_name: 'Various Artists',
  folder_name: '2019 - Various Artists - Northern Tales' };
const MOVE_ACTION = 'library.files.move';

function foundTrackQueue(row = FOLDER_ROW, allowed = [MOVE_ACTION]) {
  return queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'release_folder', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.review, release_folder: { albums: [{ ...FOUND_ALBUM, rows: [row] }], next_after: null } } } } },
  { allowed });
}

test('a track in another album\'s folder is listed under its kind as moving to its release\'s own folder', async () => {
  const { context, detail } = foundTrackQueue();
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.match(text(html), /Track from a release you don(&#39;|')t have 1 album, 1 change/);
  const row = shownRow(html, 'Lantern Song');
  assert.match(row, /data-cdt-column="field"[^>]*>Folder</);
  assert.match(text(row), /7 · Lantern Song.*In a shared folder → New folder/);
  assert.match(row, /data-edits-queue-row-action="approve"/);
});

test('its "Move to" line sits under its row: the folder to hold the album folder, the app\'s name dim after it', async () => {
  const { context, detail } = foundTrackQueue();
  await context.loadUtilityEditsQueue(true);
  const line = shownRow(detail.innerHTML, 'Move to');

  assert.match(line, /^"[^"]*:move"/, 'keyed to its row');
  assert.match(detail.innerHTML, /class="[^"]*compact-data-table-row--attached[^"]*" data-cdt-row-key="[^"]*:move"/,
    'attached to its row');
  assert.match(line, /<span class="edits-queue-move__label">Move to<\/span>/);
  assert.match(line, /<input[^>]*value=""[^>]*placeholder="Folder for the album"/);
  assert.match(line, /data-path-input-suffix data-path-input-suffix-editable>\/2019 - Various Artists - Northern Tales</);
  assert.ok(detail.innerHTML.indexOf('Lantern Song') < detail.innerHTML.indexOf('Move to'), 'right under its row');
});

const approveButton = (html) => html.match(/<button[^>]*data-edits-queue-row-action="approve"[^>]*>/)[0];

test('a found track\'s row has no Approve to press, and says why, until its folder is named', async () => {
  const { context, detail } = foundTrackQueue();
  await context.loadUtilityEditsQueue(true);
  const rowId = context.editsQueueShownListedRows().find((row) => row.field === 'folder').id;

  assert.match(approveButton(shownRow(detail.innerHTML, 'Lantern Song')), /\sdisabled/);
  assert.match(text(shownRow(detail.innerHTML, 'Lantern Song')), /New folder Choose a folder first/);

  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'X:/Library/Scores'));
  assert.doesNotMatch(approveButton(shownRow(detail.innerHTML, 'Lantern Song')), /\sdisabled/, 'named: it can be approved');
  assert.doesNotMatch(detail.innerHTML, /Choose a folder first/);
  assert.match(shownRow(detail.innerHTML, 'Move to'), /value="X:\/Library\/Scores"/);

  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, ''));
  assert.match(approveButton(shownRow(detail.innerHTML, 'Lantern Song')), /\sdisabled/, 'emptied: not any more');
});

test('Approve selected passes by a row without a folder', async () => {
  const { context } = foundTrackQueue();
  await context.loadUtilityEditsQueue(true);
  const row = context.editsQueueShownListedRows().find((entry) => entry.field === 'folder');

  assert.equal(vm.runInContext('editsQueueApprovable', context)(row), false);
  assert.equal(vm.runInContext('editsQueueApprovable', context)({ ...row, move_parent: 'X:/Library/Scores' }), true);
});

test('an album\'s files outside its folder show the whole path they move to, and an emptied box shows it again', async () => {
  const row = { ...FOLDER_ROW, disc_number: 0, track_number: 0, current_value: 'Ember extra', proposed_value: 'Ember',
    kind: 'album_folder', local_track_id: 44, move_home: 'X:/Library/Fixture Avenue/Ember' };
  const { context, detail, requests } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'album_folder', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.review, album_folder: { albums: [{ ...FOUND_ALBUM, rows: [row] }], next_after: null } } } },
  'PUT /api/musicbrainz/corrections/move-target': { status: 200, body: { saved: true, folder_name: 'Ember' } } },
  { allowed: [MOVE_ACTION] });
  await context.loadUtilityEditsQueue(true);
  const line = () => shownRow(detail.innerHTML, 'Move to');

  assert.match(line(), /value="X:\/Library\/Fixture Avenue\/Ember"/);
  assert.doesNotMatch(line(), /data-path-input-suffix/, 'nothing is added to the path');
  assert.doesNotMatch(approveButton(shownRow(detail.innerHTML, 'Ember extra')), /\sdisabled/);
  assert.doesNotMatch(detail.innerHTML, /Choose a folder first/);

  const rowId = context.editsQueueShownListedRows().find((entry) => entry.field === 'folder').id;
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'X:/Library/Elsewhere'));
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, ''));
  assert.match(line(), /value="X:\/Library\/Fixture Avenue\/Ember"/, 'the album\'s own folder again');
  assert.deepEqual(requests.filter(([method]) => method === 'PUT').map(([, , body]) => body.parent_path), ['X:/Library/Elsewhere', '']);
});

test('a saved folder shows as typed, with the user\'s own album folder name', async () => {
  const { context, detail } = foundTrackQueue({ ...FOLDER_ROW, move_parent: 'X:/Library/Soundtracks',
    move_folder: 'Northern Tales (Score)', move_folder_custom: true });
  await context.loadUtilityEditsQueue(true);
  const line = shownRow(detail.innerHTML, 'Move to');

  assert.match(line, /value="X:\/Library\/Soundtracks"/);
  assert.match(line, /data-path-input-suffix data-path-input-suffix-editable>\/Northern Tales \(Score\)</);
});

test('without the right to move files the row shows, but no "Move to" line', async () => {
  const { context, detail } = foundTrackQueue(FOLDER_ROW, []);
  await context.loadUtilityEditsQueue(true);

  assert.match(text(detail.innerHTML), /In a shared folder → New folder/);
  assert.doesNotMatch(detail.innerHTML, /Move to|compact-data-table-row--attached/);
});

test('a named folder is saved by its track; a refusal says why', async () => {
  const url = 'PUT /api/musicbrainz/corrections/move-target';
  const { context, requests, toasts } = loadContext({ activeTab: 'edits-queue', allowed: [MOVE_ACTION], responses: {
    [url]: { status: 200, body: { saved: true, folder_name: '2019 - Various Artists - Northern Tales' } } } });

  assert.equal(await context.saveEditsQueueMoveTarget({ albumKey: 'northern', trackId: 41, parentPath: ' X:/Library/Scores ',
    folderName: '2019 - Various Artists - Northern Tales', custom: false }), '');
  assert.deepEqual(requests.at(-1), ['PUT', '/api/musicbrainz/corrections/move-target', { album_key: 'northern',
    local_track_id: 41, parent_path: 'X:/Library/Scores', folder_name: '2019 - Various Artists - Northern Tales',
    folder_name_custom: false }]);

  const refused = loadContext({ activeTab: 'edits-queue', allowed: [MOVE_ACTION], responses: {
    [url]: { status: 400, body: { detail: "That folder doesn't exist" } } } });
  assert.equal(await refused.context.saveEditsQueueMoveTarget({ albumKey: 'northern', trackId: 41, parentPath: 'X:/Nope',
    folderName: 'Name', custom: true }), "That folder doesn't exist");
});

function moveLineEvent(rowId, value, { adopted = false } = {}) {
  const line = { getAttribute: (name) => (name === 'data-edits-queue-move' ? rowId
    : name === 'data-edits-queue-move-adopted' ? (adopted ? '1' : null) : null) };
  return { target: { value, closest: (selector) => (selector === '[data-edits-queue-move]' ? line : null) } };
}

test('a "Move to" box is saved when it changes: the album folder\'s name follows the app until the user takes it', async () => {
  const url = 'PUT /api/musicbrainz/corrections/move-target';
  const { context, requests } = foundTrackQueue();
  await context.loadUtilityEditsQueue(true);
  const rowId = context.editsQueueShownListedRows().find((row) => row.field === 'folder').id;
  const sent = () => requests.filter(([method, path]) => `${method} ${path}` === url).map(([, , body]) => body);

  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'X:/Library/Scores'));
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'X:/Library/Scores/Northern Tales (Score)', { adopted: true }));
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, '  '));

  assert.deepEqual(sent(), [
    { album_key: 'northern', local_track_id: 41, parent_path: 'X:/Library/Scores',
      folder_name: '2019 - Various Artists - Northern Tales', folder_name_custom: false },
    { album_key: 'northern', local_track_id: 41, parent_path: 'X:/Library/Scores', folder_name: 'Northern Tales (Score)',
      folder_name_custom: true },
    { album_key: 'northern', local_track_id: 41, parent_path: '', folder_name: 'Northern Tales (Score)',
      folder_name_custom: true }]);
  const row = context.editsQueueShownListedRows().find((entry) => entry.id === rowId);
  assert.deepEqual([row.move_parent, row.move_folder, row.move_folder_custom], ['', 'Northern Tales (Score)', true],
    'a later render keeps what was saved');
});

test('a "Move to" folder that can\'t be used says so at its box, which keeps the text, and nothing moves to the one before it', async () => {
  const url = 'PUT /api/musicbrainz/corrections/move-target';
  const { context, detail, requests, toasts } = foundTrackQueue({ ...FOLDER_ROW, move_parent: 'X:/Library/Scores',
    move_folder: 'an older name', move_folder_custom: false });
  await context.loadUtilityEditsQueue(true);
  assert.match(shownRow(detail.innerHTML, 'Move to'), /value="X:\/Library\/Scores"[\s\S]*>\/2019 - Various Artists - Northern Tales</,
    'the proposed folder, and the name the app gives now');
  const real = context.fetch;
  context.fetch = async (address, options) => (JSON.parse(options?.body || '{}').parent_path === 'X:/Nope'
    ? { ok: false, status: 400, json: async () => ({ detail: "That folder doesn't exist" }) } : real(address, options));
  const rowId = context.editsQueueShownListedRows().find((row) => row.field === 'folder').id;
  assert.equal(await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'X:/Nope')), false);
  const line = shownRow(detail.innerHTML, 'Move to');
  assert.match(line, /ui-path-input--invalid[\s\S]*value="X:\/Nope"[^>]*aria-invalid="true"[\s\S]*role="alert">That folder doesn(&#39;|')t exist</);
  assert.deepEqual(toasts, [], 'at the box, not in an alert');
  assert.deepEqual(requests.filter(([method, path]) => `${method} ${path}` === url).map(([, , body]) => body.parent_path), [''],
    'the folder saved before is cleared');

  // Approve sends nothing while no folder is named.
  const [row] = context.editsQueueShownListedRows().filter((entry) => entry.id === rowId);
  await context.decideEditsQueueRows('approve', row.members);
  assert.equal(requests.filter(([method]) => method === 'POST').length, 0);
  assert.equal(await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'X:/Library/Scores')), true);
  assert.doesNotMatch(detail.innerHTML, /ui-path-input--invalid|doesn(&#39;|')t exist/);
});

test('a found track with no folder named cannot be approved, and its box says so; other changes picked with it are', async () => {
  const { context, detail, requests } = foundTrackQueue();
  await context.loadUtilityEditsQueue(true);
  const rows = context.editsQueueShownListedRows().filter((row) => row.section === 'review');
  const folder = rows.find((row) => row.kind === 'release_folder');
  const other = rows.find((row) => row.kind !== 'release_folder' && row.state === 'pending');
  await context.decideEditsQueueRows('approve', [...folder.members, ...other.members]);
  const [sent] = requests.filter(([method]) => method === 'POST').map(([, , body]) => body.rows);
  assert.ok(sent.length && sent.every((row) => row.field !== 'folder'));
  await context.loadUtilityEditsQueue(true);
  await context.decideEditsQueueRows('approve', context.editsQueueShownListedRows().find((row) => row.kind === 'release_folder').members);
  assert.match(shownRow(detail.innerHTML, 'Move to'), /role="alert">Name the folder for the album first\.</);
  assert.equal(requests.filter(([method]) => method === 'POST').length, 1);
});

test('an album\'s files outside its folder are listed as moving from that folder, named so that two of one name are told apart', async () => {
  const row = { field: 'folder', disc_number: 0, track_number: 0, current_value: 'Ember extra', proposed_value: 'Ember',
    kind: 'album_folder', mode: 'review', state: 'pending', local_track_id: 44, move_from: 'Inbox/Ember', move_home: 'X:/Music/Ember' };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'album_folder', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.review, album_folder: { albums: [{ ...ALBUM, album_title: 'Ember', rows: [row] }],
      next_after: null } } } } }, { allowed: [MOVE_ACTION] });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.match(text(html), /Album in multiple folders 1 album, 1 change/);
  const shown = shownRow(html, 'Inbox/Ember');
  assert.match(shown, /data-cdt-column="field"[^>]*>Folder</);
  assert.match(text(shown), /Inbox\/Ember/);
  assert.doesNotMatch(text(shown), /→|New folder/, 'the folder they go to exists: Move to names it, no chip does');
  assert.match(shownRow(html, 'Move to'), /value="X:\/Music\/Ember"/, 'the folder they go to');
});

test('a refused folder for an album\'s outside files moves nothing: no Approve until it is put right or emptied', async () => {
  const row = { ...FOLDER_ROW, disc_number: 0, track_number: 0, current_value: 'Ember extra', proposed_value: 'Ember',
    kind: 'album_folder', local_track_id: 44, move_home: 'X:/Library/Ember' };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'album_folder', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.review, album_folder: { albums: [{ ...FOUND_ALBUM, rows: [row] }], next_after: null } } } },
  'PUT /api/musicbrainz/corrections/move-target': { status: 200, body: { saved: true, folder_name: '.' } } },
  { allowed: [MOVE_ACTION] });
  await context.loadUtilityEditsQueue(true);
  const real = context.fetch;
  context.fetch = async (address, options) => (JSON.parse(options?.body || '{}').parent_path === 'X:/Nope'
    ? { ok: false, status: 400, json: async () => ({ detail: "That folder doesn't exist" }) } : real(address, options));
  const rowId = context.editsQueueShownListedRows().find((entry) => entry.field === 'folder').id;
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'X:/Nope'));
  assert.match(approveButton(shownRow(detail.innerHTML, 'Ember extra')), /\sdisabled/);
  assert.match(shownRow(detail.innerHTML, 'Move to'), /value="X:\/Nope"[\s\S]*doesn(&#39;|')t exist/);
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, ''));
  assert.doesNotMatch(approveButton(shownRow(detail.innerHTML, 'Ember extra')), /\sdisabled/);
  assert.match(shownRow(detail.innerHTML, 'Move to'), /value="X:\/Library\/Ember"/);
});

test('while suggestions are being updated the queue says how many albums of how many are done, under its controls', async () => {
  const queue = (refreshing) => queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200,
    body: { ...REVIEW, refreshing, pages: FIRST_PAGES.review } } });
  const { context, detail } = queue({ checked: 1240, total: 14000 });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  const alert = html.match(/<div data-edits-queue-refreshing><section class="on-page-alert on-page-alert--info[^"]*" role="status"[\s\S]*?<\/section><\/div>/);
  assert.ok(alert, 'one info status alert');
  assert.match(alert[0], /^<div data-edits-queue-refreshing><section class="[^"]*\bon-page-alert--compact\b/, 'the compact alert');
  assert.equal(text(alert[0]), 'Updating suggestions 1,240 of 14,000 albums');
  assert.match(alert[0], /<strong class="on-page-alert__title">Updating suggestions<\/strong><label class="on-page-alert__progress">/);
  assert.match(alert[0], /<progress max="100" value="9" aria-label="1,240 of 14,000 albums">/);
  assert.ok(html.indexOf('edits-queue-controls') < html.indexOf('data-edits-queue-refreshing'), 'under the controls');

  const done = queue(null);
  await done.context.loadUtilityEditsQueue(true);
  assert.doesNotMatch(done.detail.innerHTML, /data-edits-queue-refreshing|Updating suggestions/);
});

test('while one-file albums are measured the queue says how many files of how many are done, in the same alert place', async () => {
  const queue = (measuring, refreshing = null) => queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': {
    status: 200, body: { ...REVIEW, refreshing, measuring, pages: FIRST_PAGES.review } } });
  const { context, detail } = queue({ checked: 3, total: 12 });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  const alert = html.match(/<div data-edits-queue-measuring><section class="on-page-alert on-page-alert--info[^"]*" role="status"[\s\S]*?<\/section><\/div>/);
  assert.ok(alert, 'one info status alert');
  assert.match(alert[0], /^<div data-edits-queue-measuring><section class="[^"]*\bon-page-alert--compact\b/, 'the compact alert');
  assert.equal(text(alert[0]), 'Finding the gaps between songs\u2026 3 of 12 files');
  assert.match(alert[0], /<progress max="100" value="25" aria-label="3 of 12 files">/);
  assert.ok(html.indexOf('edits-queue-controls') < html.indexOf('data-edits-queue-measuring'), 'under the controls');

  // Beside a refresh, each says its own progress, the refresh first.
  const both = queue({ checked: 3, total: 12 }, { checked: 1, total: 4 });
  await both.context.loadUtilityEditsQueue(true);
  assert.ok(both.detail.innerHTML.indexOf('data-edits-queue-refreshing') < both.detail.innerHTML.indexOf('data-edits-queue-measuring'));

  const done = queue(null);
  await done.context.loadUtilityEditsQueue(true);
  assert.doesNotMatch(done.detail.innerHTML, /data-edits-queue-measuring|Finding the gaps/);
});

// An album held as one file of its whole release: its CUE sheet (applied, written) and its split (waiting).
const CUE_ROW = { field: 'cue', disc_number: 0, track_number: 0, current_value: 'Harbor Lights.mp3', proposed_value: '3',
  kind: 'one_file_cue', mode: 'auto', state: 'written' };
const SPLIT_ROW = { field: 'split', disc_number: 0, track_number: 0, current_value: 'Harbor Lights.mp3', proposed_value: '3',
  kind: 'one_file_split', mode: 'review', state: 'pending' };
const SPLIT_PLAN_URL = 'GET /api/musicbrainz/corrections/split-plan?album_key=harbor';
const ONE_FILE_ALBUM = { ...ALBUM, album_key: 'harbor', album_title: 'Harbor Lights' };

// The row whose one file becomes 3 `parts` (tracks: its CUE sheet; files: its split).
const oneFileRow = (html, parts) => html.split('data-cdt-row-key=').find((part) => text(part).includes(`One file → 3 ${parts}`)) || '';

function oneFileQueue({ cue = CUE_ROW, allowed = [MOVE_ACTION, 'library.files.edit_tags'], extra = {} } = {}) {
  return queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [...REVIEW.kinds, { kind: 'one_file_split', albums: 1, rows: 1 }],
      pages: { ...FIRST_PAGES.review, one_file_split: { albums: [{ ...ONE_FILE_ALBUM, rows: [SPLIT_ROW] }], next_after: null } } } },
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED,
      kinds: [...APPLIED.kinds, { kind: 'one_file_cue', albums: 1, rows: 1 }],
      pages: { ...FIRST_PAGES.applied, one_file_cue: { albums: [{ ...ONE_FILE_ALBUM, rows: [cue] }], next_after: null } } } },
    ...extra }, { allowed });
}

test('an album in one file lists its written CUE sheet as applied with Undo, and its split waiting with Split', async () => {
  const { context, detail } = oneFileQueue();
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.match(text(html), /Album in one file: CUE sheet 1 album, 1 change/);
  assert.match(text(html), /Album in one file: split suggested 1 album, 1 change/);
  const cue = oneFileRow(html, 'tracks');
  assert.match(text(cue), /One file → 3 tracks/);
  assert.match(cue, /ui-status-badge[^>]*>Applied</);
  assert.match(cue, /data-edits-queue-row-action="undo"/);
  const split = oneFileRow(html, 'files');
  assert.ok(split, 'the split row');
  assert.match(split, /data-edits-queue-row-action="approve"[^>]*>[\s\S]*?Split/);
});

test('an approved one-file row whose write failed says so after its change, and keeps its green Split and Undo', async () => {
  const failed = { ...SPLIT_ROW, state: 'approved', reason: 'The CUE sheet could not be written.' };
  const { context, detail } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [{ kind: 'one_file_split', albums: 1, rows: 1 }],
      pages: { one_file_split: { albums: [{ ...ONE_FILE_ALBUM, rows: [failed] }], next_after: null } } } } },
  { allowed: [MOVE_ACTION, 'library.files.edit_tags'] });
  await context.loadUtilityEditsQueue(true);
  const split = oneFileRow(detail.innerHTML, 'files');

  assert.match(text(split), /One file → 3 files Couldn(&#39;|')t write CUE/, 'after its change, clear of the row\'s buttons');
  assert.deepEqual(split.slice(split.indexOf('edits-queue-row-actions')).match(/ui-status-badge/g), null, 'nothing beside the buttons');
  assert.match(split, /data-edits-queue-row-action="approve"[^>]*aria-pressed="true"|aria-pressed="true"[^>]*data-edits-queue-row-action="approve"/);
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-top-action="approve"/,
    'with only an album in one file waiting, Approve all has nothing to approve (nor to unapprove)');
  assert.match(split, /data-edits-queue-row-action="undo"/);
  assert.doesNotMatch(text(split), /could not be written|Not written/, 'the reason is in the run summary and Log History');
});

test('a CUE sheet already there that the app does not play waits in review as its replacement, with Approve and Undo', async () => {
  const replace = { ...CUE_ROW, field: 'cue_replace', mode: 'review', state: 'pending' };
  const { context, detail } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [...REVIEW.kinds, { kind: 'one_file_cue', albums: 1, rows: 1 }],
      pages: { ...FIRST_PAGES.review, one_file_cue: { albums: [{ ...ONE_FILE_ALBUM, rows: [replace] }], next_after: null } } } } },
  { allowed: [MOVE_ACTION, 'library.files.edit_tags'] });
  await context.loadUtilityEditsQueue(true);
  const cue = oneFileRow(detail.innerHTML, 'tracks');

  assert.match(text(cue), /Replace CUE sheet/);
  assert.match(cue, /data-edits-queue-row-action="approve"/);
  assert.match(cue, /data-edits-queue-row-action="undo"/);
  assert.doesNotMatch(cue, /Not written/);
});

test('a FLAC image in one file waits as one CUE sheet row with Split, its dialog listing the tracks', async () => {
  const flac = { ...CUE_ROW, current_value: 'Harbor Lights.flac', mode: 'review', state: 'pending' };
  // Each part's start in CUE frames (75 a second), where its sheet puts it; a cut with no gap found is a best guess.
  const plan = { file_name: 'Harbor Lights.flac', cue: true, format: null, parts: [
    { name: 'Harbor Gate', length_seconds: 185, start: 0, note: null },
    { name: 'Low Tide', length_seconds: 62, start: 185 * 75, note: 'best_guess' },
    { name: 'Copper Morning', length_seconds: 240, start: 247 * 75 + 40, note: null }] };
  const { context, detail, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [{ kind: 'one_file_cue', albums: 1, rows: 1 }],
      pages: { one_file_cue: { albums: [{ ...ONE_FILE_ALBUM, rows: [flac] }], next_after: null } } } },
    [SPLIT_PLAN_URL]: { status: 200, body: plan } }, { allowed: ['library.files.edit_tags'] });
  const dialogs = [];
  context.showAppFormDialog = async (options) => { dialogs.push(options); return true; };
  await context.loadUtilityEditsQueue(true);
  const cue = oneFileRow(detail.innerHTML, 'tracks');
  assert.match(cue, /data-edits-queue-row-action="approve"[^>]*>[\s\S]*?Split/);
  assert.match(cue, /data-edits-queue-row-action="undo"/);
  assert.doesNotMatch(cue, /Applied/);

  const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'one_file_cue');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
    'data-edits-queue-row-id': row.id }), preventDefault() {} });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.equal(dialogs[0].title, 'Split into 3 tracks?');
  assert.match(text(dialogs[0].contentHtml),
    /Track Start Length .*Harbor Gate 0:00 3:05 .*Low Tide 3:05 Best guess 1:02 .*Copper Morning 4:07 4:00/);
  assert.match(dialogs[0].contentHtml, /ui-status-badge[^>]*>Best guess</, 'the shared status badge');
  assert.equal((dialogs[0].contentHtml.match(/Best guess/g) || []).length, 1);
  assert.deepEqual(requests.filter(([method, url]) => method === 'POST' && url.endsWith('/rows/approve'))
    .map(([, , body]) => body.rows.map((entry) => entry.field)), [['cue']]);
});

test('a Split dialog whose songs cannot be placed yet shows no starts', async () => {
  const flac = { ...CUE_ROW, current_value: 'Harbor Lights.flac', mode: 'review', state: 'pending' };
  const plan = { file_name: 'Harbor Lights.flac', cue: true, format: null, parts: [
    { name: 'Harbor Gate', length_seconds: 185, start: null, note: null },
    { name: 'Low Tide', length_seconds: 62, start: null, note: null }] };
  const { context } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [{ kind: 'one_file_cue', albums: 1, rows: 1 }],
      pages: { one_file_cue: { albums: [{ ...ONE_FILE_ALBUM, rows: [flac] }], next_after: null } } } },
    [SPLIT_PLAN_URL]: { status: 200, body: plan } }, { allowed: ['library.files.edit_tags'] });
  const dialogs = [];
  context.showAppFormDialog = async (options) => { dialogs.push(options); return false; };
  await context.loadUtilityEditsQueue(true);
  const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'one_file_cue');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
    'data-edits-queue-row-id': row.id }), preventDefault() {} });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.match(text(dialogs[0].contentHtml), /Harbor Gate 3:05 .*Low Tide 1:02/);
  assert.doesNotMatch(text(dialogs[0].contentHtml), /0:00|Best guess/);
});

test('Clear applied sits beside Undo, enabled only with applied changes, and clears them as one request', async () => {
  const url = 'POST /api/musicbrainz/corrections/clear-applied';
  const { context, detail, requests } = oneFileQueue({ extra: { [url]: { status: 200, body: { cleared: 1 } } } });
  await context.loadUtilityEditsQueue(true);
  const button = detail.innerHTML.match(/<button[^>]*data-edits-queue-clear-applied[^>]*>[\s\S]*?<\/button>/)?.[0] || '';
  assert.match(text(button), /Clear applied/);
  assert.doesNotMatch(button, /disabled/);
  assert.match(detail.innerHTML, /data-edits-queue-top-action="undo"[\s\S]*data-edits-queue-clear-applied/, 'beside Undo');

  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-clear-applied': '1' }), preventDefault() {} });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests.filter(([method, path]) => `${method} ${path}` === url).length, 1);

  const { context: empty, detail: none } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [{ kind: 'one_file_split', albums: 1, rows: 1 }],
      pages: { one_file_split: { albums: [{ ...ONE_FILE_ALBUM, rows: [SPLIT_ROW] }], next_after: null } } } },
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED, kinds: [], pages: {} } } },
  { allowed: [MOVE_ACTION] });
  await empty.loadUtilityEditsQueue(true);
  assert.match(none.innerHTML.match(/<button[^>]*data-edits-queue-clear-applied[^>]*>/)?.[0] || '', /disabled/);
});

test('without moving files allowed a split row offers no Split, and without writing files a written sheet no Undo', async () => {
  const { context, detail } = oneFileQueue({ allowed: [] });
  await context.loadUtilityEditsQueue(true);
  const split = oneFileRow(detail.innerHTML, 'files');

  assert.doesNotMatch(split, /data-edits-queue-row-action="approve"/);
  assert.match(oneFileRow(detail.innerHTML, 'tracks'), /<button[^>]*disabled[^>]*data-edits-queue-row-action="undo"|data-edits-queue-row-action="undo"[^>]*disabled/);
});

test('the Split dialog says how its new files are made, and its approval keeps a disc image\'s FLAC or MP3', async () => {
  const said = {};
  const sent = {};
  for (const [key, format, dsd] of [['copy', 'copy', false], ['flac', 'flac', false], ['mp3', 'mp3', false],
    ['dsd', 'flac', true], ['dsdMp3', 'mp3', true]]) {
    const plan = { file_name: 'Harbor Lights.iso.wv', cue: false, format, dsd,
      parts: [{ name: 'Harbor Gate', length_seconds: 185 }] };
    const { context, detail, requests } = oneFileQueue({ extra: { [SPLIT_PLAN_URL]: { status: 200, body: plan } } });
    context.showAppFormDialog = async (options) => { said[key] = options.description; return true; };
    await context.loadUtilityEditsQueue(true);
    const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'one_file_split');
    context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
      'data-edits-queue-row-id': row.id }), preventDefault() {} });
    for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
    assert.ok(detail);
    sent[key] = requests.filter(([method, url]) => method === 'POST' && url.endsWith('/rows/approve'))
      .map(([, , body]) => body.split_format ?? null);
  }
  assert.deepEqual(sent, { copy: [null], flac: ['flac'], mp3: ['mp3'], dsd: ['flac'], dsdMp3: ['mp3'] },
    'an MP3 only cut has no format');
  assert.match(said.copy, /^Harbor Lights\.iso\.wv is cut into the release's 1 tracks without re-encoding\. /);
  assert.match(said.flac, /tracks as FLAC files, without quality loss\. Each new file gets its track's tags\./);
  assert.match(said.mp3, /tracks as MP3 files \(320 kbps\), with some quality loss\. Each new file/);
  // DSD has no PCM form to keep exactly: its FLAC files make no promise of no loss.
  assert.match(said.dsd, /tracks as 24-bit FLAC files\. Each new file gets its track's tags\./);
  assert.doesNotMatch(said.dsd, /without quality loss/);
  assert.match(said.dsdMp3, /tracks as MP3 files \(320 kbps\), with some quality loss\. Each new file/);
});

test('Split opens its dialog: Approve turns the row green, Cancel keeps it as it was, and a green Split offers Unapprove', async () => {
  const plan = { file_name: 'Harbor Lights.mp3', parts: [{ name: '01 - Harbor Gate.mp3', length_seconds: 185 },
    { name: '02 - Low Tide.mp3', length_seconds: 62 }, { name: '03 - Copper Morning.mp3', length_seconds: 240 }] };
  // The server says how many changes it decided, as it always does.
  const { context, requests } = oneFileQueue({ extra: { [SPLIT_PLAN_URL]: { status: 200, body: plan },
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 1 } },
    'POST /api/musicbrainz/corrections/rows/unapprove': { status: 200, body: { decided: 1 } } } });
  const dialogs = [];
  let answer = null;
  context.showAppFormDialog = async (options) => { dialogs.push(options); return answer; };
  await context.loadUtilityEditsQueue(true);
  const row = () => context.editsQueueShownListedRows().find((entry) => entry.kind === 'one_file_split');
  const press = async () => {
    context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
      'data-edits-queue-row-id': row().id }), preventDefault() {} });
    for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  };
  const decisions = () => requests.filter(([method, url]) => method === 'POST' && /\/rows\/(un)?approve$/.test(url))
    .map(([, url, body]) => [url.split('/').pop(), body.rows.map((entry) => entry.field)]);

  // A suggestion: the dialog offers Approve (primary) beside Cancel; Cancel decides nothing.
  await press();
  assert.deepEqual([dialogs[0].submitLabel, dialogs[0].submitVariant, dialogs[0].buttonSize], ['Approve', 'primary', 'small']);
  assert.match(text(dialogs[0].contentHtml), /01 - Harbor Gate\.mp3 3:05 .*02 - Low Tide\.mp3 1:02 .*03 - Copper Morning\.mp3 4:00/);
  assert.match(dialogs[0].contentHtml, /data-cdt-frame="none"/, 'no box inside the dialog box');
  assert.deepEqual(decisions(), [], 'Cancel decides nothing');
  assert.equal(row().state, 'pending', 'and the row stays a suggestion');

  // Approve: that one row approved, its Split green (pressed).
  answer = true;
  await press();
  assert.deepEqual(decisions(), [['approve', ['split']]]);
  assert.equal(row().state, 'approved');

  // The green Split opens the same dialog with Unapprove (tonal); Cancel keeps it approved, Unapprove returns it.
  answer = null;
  await press();
  assert.deepEqual([dialogs[2].submitLabel, dialogs[2].submitVariant], ['Unapprove', 'tonal']);
  assert.equal(row().state, 'approved');
  answer = true;
  await press();
  assert.deepEqual(decisions(), [['approve', ['split']], ['unapprove', ['split']]]);
  assert.equal(row().state, 'pending', 'a suggestion again, still listed');
});

test('Split of an album in several files shows one table per file under its name and approves each file', async () => {
  const sideA = { ...SPLIT_ROW, track_number: 1, current_value: 'Side A.mp3', proposed_value: '2' };
  const sideB = { ...SPLIT_ROW, track_number: 2, current_value: 'Side B.mp3', proposed_value: '1' };
  const planA = { file_name: 'Side A.mp3', format: 'copy', parts: [{ name: '01 - Lantern Suite.mp3', length_seconds: 281 },
    { name: '02 - Ferry Song.mp3', length_seconds: 281, start: 21075, note: 'best_guess' }] };
  const planB = { file_name: 'Side B.mp3', format: 'copy', parts: [{ name: '03 - Harbor Gate.mp3', length_seconds: 611 }] };
  const { context, requests } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [{ kind: 'one_file_split', albums: 1, rows: 2 }],
      pages: { one_file_split: { albums: [{ ...ONE_FILE_ALBUM, rows: [sideA, sideB] }], next_after: null } } } },
    [`${SPLIT_PLAN_URL}&part=1`]: { status: 200, body: planA },
    [`${SPLIT_PLAN_URL}&part=2`]: { status: 200, body: planB } },
  { allowed: [MOVE_ACTION, 'library.files.edit_tags'] });
  const dialogs = [];
  context.showAppFormDialog = async (options) => { dialogs.push(options); return true; };
  await context.loadUtilityEditsQueue(true);
  const second = context.editsQueueShownListedRows().find((entry) => entry.current_value === 'Side B.mp3');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
    'data-edits-queue-row-id': second.id }), preventDefault() {} });
  for (let turn = 0; turn < 8; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  // Each file read alone; one dialog for the album, with a table per file under its name, the tracks numbered on.
  assert.deepEqual(requests.filter(([method, url]) => method === 'GET' && url.includes('/split-plan')).map(([, url]) => url),
    ['/api/musicbrainz/corrections/split-plan?album_key=harbor&part=1', '/api/musicbrainz/corrections/split-plan?album_key=harbor&part=2']);
  assert.equal(dialogs.length, 1);
  assert.equal(dialogs[0].title, 'Split into 3 files?');
  assert.match(dialogs[0].description, /^Side A\.mp3 and Side B\.mp3 are cut into the release's 3 tracks without re-encoding\./);
  assert.equal((dialogs[0].contentHtml.match(/class="compact-data-table"/g) || []).length, 2);
  assert.match(text(dialogs[0].contentHtml),
    /Side A\.mp3 .*1 01 - Lantern Suite\.mp3 4:41 .*2 02 - Ferry Song\.mp3 4:41 Best guess .*Side B\.mp3 .*3 03 - Harbor Gate\.mp3 10:11/);
  // Each file's approval keeps its own file's plan: one approval per file, in file order.
  assert.deepEqual(requests.filter(([method, url]) => method === 'POST' && url.endsWith('/rows/approve'))
    .map(([, , body]) => body.rows.map((entry) => [entry.field, entry.track_number])), [[['split', 1]], [['split', 2]]]);
});

test('Split of two files of one album with the same name names each by its folder, as its row shows it', async () => {
  const cd1 = { ...SPLIT_ROW, track_number: 1, current_value: 'CD1/Image.mp3', proposed_value: '1' };
  const cd2 = { ...SPLIT_ROW, track_number: 2, current_value: 'CD2/Image.mp3', proposed_value: '1' };
  const plan = (name) => ({ file_name: 'Image.mp3', format: 'copy', parts: [{ name, length_seconds: 281 }] });
  const { context } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [{ kind: 'one_file_split', albums: 1, rows: 2 }],
      pages: { one_file_split: { albums: [{ ...ONE_FILE_ALBUM, rows: [cd1, cd2] }], next_after: null } } } },
    [`${SPLIT_PLAN_URL}&part=1`]: { status: 200, body: plan('01 - Lantern Suite.mp3') },
    [`${SPLIT_PLAN_URL}&part=2`]: { status: 200, body: plan('02 - Ferry Song.mp3') } },
  { allowed: [MOVE_ACTION, 'library.files.edit_tags'] });
  const dialogs = [];
  context.showAppFormDialog = async (options) => { dialogs.push(options); return false; };
  await context.loadUtilityEditsQueue(true);
  const second = context.editsQueueShownListedRows().find((entry) => entry.current_value === 'CD2/Image.mp3');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
    'data-edits-queue-row-id': second.id }), preventDefault() {} });
  for (let turn = 0; turn < 8; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.match(dialogs[0].description, /^CD1\/Image\.mp3 and CD2\/Image\.mp3 are cut into the release's 2 tracks/);
  assert.match(text(dialogs[0].contentHtml),
    /CD1\/Image\.mp3 .*1 01 - Lantern Suite\.mp3 4:41 .*CD2\/Image\.mp3 .*2 02 - Ferry Song\.mp3 4:41/);
});

test('Undo of a written CUE sheet asks the app to remove it; a refusal is shown as its reason', async () => {
  const url = 'POST /api/musicbrainz/corrections/written-cue/undo';
  const { context, requests, toasts } = oneFileQueue({ extra: { [url]: { status: 409,
    body: { detail: 'The CUE sheet was changed since it was written, so it was kept.' } } } });
  await context.loadUtilityEditsQueue(true);
  const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'one_file_cue');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'undo',
    'data-edits-queue-row-id': row.id }), preventDefault() {} });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(requests.filter(([method, path]) => `${method} ${path}` === url).map(([, , body]) => body),
    [{ album_key: 'harbor', part: 0, file: 'Harbor Lights.mp3' }]);
  assert.ok(!requests.some(([method, path]) => method === 'POST' && path.endsWith('/rows/undo')), 'not a row undo');
  assert.deepEqual(toasts.at(-1), ['error', 'The CUE sheet was changed since it was written, so it was kept.']);
});

test('a file of several names its part to the Undo of its CUE sheet and to its Split dialog', async () => {
  const url = 'POST /api/musicbrainz/corrections/written-cue/undo';
  const planUrl = 'GET /api/musicbrainz/corrections/split-plan?album_key=harbor&part=2';
  const sideB = { ...CUE_ROW, track_number: 2, current_value: 'Side B.mp3' };
  const { context, requests } = oneFileQueue({ cue: sideB, extra: { [url]: { status: 200, body: { undone: true } },
    [planUrl]: { status: 404, body: { detail: 'This album has no file to split.' } } } });
  await context.loadUtilityEditsQueue(true);
  const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'one_file_cue');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'undo',
    'data-edits-queue-row-id': row.id }), preventDefault() {} });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requests.filter(([method, path]) => `${method} ${path}` === url).map(([, , body]) => body),
    [{ album_key: 'harbor', part: 2, file: 'Side B.mp3' }]);
  await context.confirmEditsQueueSplit(row);
  assert.ok(requests.some(([method, path]) => `${method} ${path}` === planUrl), 'the dialog reads that file alone');
});

test('an undo from Log History reads the queue again: at once while it is shown, else when it is next opened', async () => {
  const { context, requests } = queueContext();
  await context.loadUtilityEditsQueue(true);
  const reads = () => requests.filter(([, url]) => url === QUEUE_URL).length;
  await context.refreshEditsQueueAfterChange();
  assert.equal(reads(), 2, 'shown: read again at once');
  context.state.utility.activeTab = 'log-history';
  assert.equal(context.refreshEditsQueueAfterChange(), null);
  assert.equal(reads(), 2, 'not shown: nothing read');
  context.state.utility.activeTab = 'edits-queue';
  await context.loadUtilityEditsQueue();
  assert.equal(reads(), 3, 'opened again: read once, with the undone changes');
  await context.loadUtilityEditsQueue();
  assert.equal(reads(), 3);
});

test('an undo while the queue is still being read marks that read outdated: shown or not, the undone changes are read', async () => {
  const { context, requests } = queueContext();
  const reads = () => requests.filter(([, url]) => url === QUEUE_URL).length;
  const queue = (expression) => vm.runInContext(`editsQueue.${expression}`, context);
  // Hidden: the read on its way ends, and the next opening reads again.
  context.state.utility.activeTab = 'log-history';
  const hidden = context.loadUtilityEditsQueue(true);
  context.refreshEditsQueueAfterChange();
  await hidden;
  assert.equal(reads(), 1);
  assert.equal(queue('kinds'), null, 'the rows read before the undo are not kept');
  context.state.utility.activeTab = 'edits-queue';
  await context.loadUtilityEditsQueue();
  assert.equal(reads(), 2, 'opened: read once, with the undone changes');
  // Shown: read again as soon as the read on its way ends.
  const shown = context.loadUtilityEditsQueue(true);
  context.refreshEditsQueueAfterChange();
  await shown;
  await queue('loading');
  assert.equal(reads(), 4);
  assert.equal(queue('loading'), null);
});

// An album whose songs are separate files in a rare lossless format: its conversion, waiting for its Convert dialog.
const CONVERT_ROW = { field: 'convert', disc_number: 0, track_number: 0, current_value: 'WavPack', proposed_value: '3',
  kind: 'files_convert', mode: 'review', state: 'pending' };
const CONVERT_PLAN_URL = 'GET /api/musicbrainz/corrections/convert-plan?album_key=tide';
const CONVERT_ALBUM = { ...ALBUM, album_key: 'tide', album_title: 'Tide Tables' };
const CONVERT_PLAN = { formats: 'WavPack', format: 'flac', dsd: false, files: [
  { name: '01 - Low Water.wv', new_name: '01 - Low Water.flac', length_seconds: 185 },
  { name: '02 - Slack.wv', new_name: '02 - Slack.flac', length_seconds: 62 },
  { name: '03 - Spring Tide.wv', new_name: '03 - Spring Tide.flac', length_seconds: 240 }] };

function convertQueue({ row = CONVERT_ROW, plan = CONVERT_PLAN, allowed = [MOVE_ACTION], settings = {}, only = false } = {}) {
  const review = only ? { ...REVIEW, kinds: [], pages: {} } : { ...REVIEW, pages: { ...FIRST_PAGES.review } };
  return queueContext({
    'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...review,
      settings: { ...(REVIEW.settings || {}), ...settings },
      kinds: [...review.kinds, { kind: 'files_convert', albums: 1, rows: 1 }],
      pages: { ...review.pages, files_convert: { albums: [{ ...CONVERT_ALBUM, rows: [row] }], next_after: null } } } },
    'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED, kinds: [], pages: {},
      settings: { ...(APPLIED.settings || {}), ...settings } } },
    [CONVERT_PLAN_URL]: plan ? { status: 200, body: plan } : { status: 404, body: { detail: 'This album has no file to convert.' } } },
  { allowed });
}
const convertRow = (html) => html.split('data-cdt-row-key=').find((part) => /\d+ files? → (FLAC|MP3)/.test(text(part))) || '';

test('an album of rare lossless files lists one waiting row with Convert, named by the library\'s format', async () => {
  const { context, detail } = convertQueue({ settings: { rare_lossless_format: 'flac' } });
  await context.loadUtilityEditsQueue(true);

  assert.match(text(detail.innerHTML), /Album in a rare lossless format: conversion suggested 1 album, 1 change/);
  const row = convertRow(detail.innerHTML);
  assert.match(text(row), /3 files → FLAC/);
  assert.match(text(row.match(/<button[^>]*data-edits-queue-row-action="approve"[^>]*>[\s\S]*?<\/button>/)?.[0] || ''), /^Convert$/);

  const mp3 = convertQueue({ row: { ...CONVERT_ROW, proposed_value: '1' }, settings: { rare_lossless_format: 'mp3' } });
  await mp3.context.loadUtilityEditsQueue(true);
  assert.match(text(convertRow(mp3.detail.innerHTML)), /1 file → MP3/);

  // With no format read (an older server), FLAC: the setting's default.
  const plain = convertQueue();
  await plain.context.loadUtilityEditsQueue(true);
  assert.match(text(convertRow(plain.detail.innerHTML)), /3 files → FLAC/);
});

test('without moving files allowed a conversion row offers no Convert', async () => {
  const { context, detail } = convertQueue({ allowed: [] });
  await context.loadUtilityEditsQueue(true);
  const row = convertRow(detail.innerHTML);

  assert.match(text(row), /3 files → FLAC/);
  assert.doesNotMatch(row, /data-edits-queue-row-action="approve"/);
});

test('a conversion is never approved by Approve all: alone in the queue it leaves Approve all nothing to do', async () => {
  const { context } = convertQueue({ only: true });
  await context.loadUtilityEditsQueue(true);

  assert.equal(context.editsQueueHasApprovable(), false);
  assert.equal(context.editsQueueAllApproved(), false);
});

test('Convert opens its dialog with each file and its new file: Approve keeps the format, Cancel changes nothing', async () => {
  const { context, requests } = convertQueue();
  const dialogs = [];
  let answer = null;
  context.showAppFormDialog = async (options) => { dialogs.push(options); return answer; };
  await context.loadUtilityEditsQueue(true);
  const row = () => context.editsQueueShownListedRows().find((entry) => entry.kind === 'files_convert');
  const press = async () => {
    context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
      'data-edits-queue-row-id': row().id }), preventDefault() {} });
    for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  };
  const decisions = () => requests.filter(([method, url]) => method === 'POST' && /\/rows\/(un)?approve$/.test(url))
    .map(([, url, body]) => [url.split('/').pop(), body.rows.map((entry) => entry.field), body.split_format ?? null]);

  await press();
  assert.equal(dialogs[0].title, 'Convert 3 files to FLAC?');
  assert.equal(dialogs[0].submitLabel, 'Approve');
  assert.equal(dialogs[0].description, '3 WavPack files are converted to FLAC files, without quality loss. '
    + 'Each new file keeps its track\'s tags and cover. '
    + 'Each original file is removed only after every new file is written and checked.');
  const table = text(dialogs[0].contentHtml);
  assert.match(table, /# File New file Length/);
  assert.match(table, /1 01 - Low Water\.wv 01 - Low Water\.flac 3:05/);
  assert.match(table, /3 03 - Spring Tide\.wv 03 - Spring Tide\.flac 4:00/);
  assert.deepEqual(decisions(), [], 'Cancel decides nothing');

  answer = true;
  await press();
  assert.deepEqual(decisions(), [['approve', ['convert'], 'flac']]);
});

test('the Convert dialog says how its new files are made: 24-bit for DSD, with loss for MP3, and one file in the singular', async () => {
  const said = {};
  for (const [key, plan] of [
    ['dsd', { ...CONVERT_PLAN, formats: 'DSD', dsd: true }],
    ['mp3', { ...CONVERT_PLAN, format: 'mp3' }],
    ['dsdMp3', { ...CONVERT_PLAN, format: 'mp3', dsd: true }],
    ['one', { ...CONVERT_PLAN, files: CONVERT_PLAN.files.slice(0, 1) }]]) {
    const { context } = convertQueue({ plan });
    context.showAppFormDialog = async (options) => { said[key] = [options.title, options.description]; return null; };
    await context.loadUtilityEditsQueue(true);
    const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'files_convert');
    context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
      'data-edits-queue-row-id': row.id }), preventDefault() {} });
    for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  }
  assert.match(said.dsd[1], /^3 DSD files are converted to 24-bit FLAC files\. Each new file keeps/);
  assert.doesNotMatch(said.dsd[1], /without quality loss/);
  assert.deepEqual([said.mp3[0], said.dsdMp3[0]], ['Convert 3 files to MP3?', 'Convert 3 files to MP3?']);
  assert.match(said.mp3[1], /are converted to MP3 files \(320 kbps\), with some quality loss\. Each new file/);
  assert.match(said.dsdMp3[1], /are converted to MP3 files \(320 kbps\), with some quality loss\./);
  assert.deepEqual(said.one, ['Convert 1 file to FLAC?', '1 WavPack file is converted to a FLAC file, without quality loss. '
    + 'The new file keeps its track\'s tags and cover. The original file is removed only after the new file is written and checked.']);
});

test('an approved conversion shows a solid Convert whose dialog offers Unapprove', async () => {
  const { context, detail, requests } = convertQueue({ row: { ...CONVERT_ROW, state: 'approved' } });
  const dialogs = [];
  context.showAppFormDialog = async (options) => { dialogs.push(options); return true; };
  await context.loadUtilityEditsQueue(true);
  const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'files_convert');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
    'data-edits-queue-row-id': row.id }), preventDefault() {} });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.ok(detail);
  assert.equal(dialogs[0].submitLabel, 'Unapprove');
  const sent = requests.filter(([method, url]) => method === 'POST' && /\/rows\/(un)?approve$/.test(url));
  assert.deepEqual(sent.map(([, url, body]) => [url.split('/').pop(), body.split_format ?? null]), [['unapprove', null]]);
});

test('a conversion that cannot be read says so and opens no dialog', async () => {
  const { context } = convertQueue({ plan: null });
  let opened = 0;
  context.showAppFormDialog = async () => { opened += 1; return null; };
  await context.loadUtilityEditsQueue(true);
  const row = context.editsQueueShownListedRows().find((entry) => entry.kind === 'files_convert');
  context.handleMusicBrainzCorrectionEvent({ target: closest({ 'data-edits-queue-row-action': 'approve',
    'data-edits-queue-row-id': row.id }), preventDefault() {} });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.equal(opened, 0);
});

// "x ~ * *" is tried on every element of the app, with every sibling of each of its ancestors.
test('no stylesheet reaches every element after a sibling', () => {
  const root = path.join(__dirname, '../../../music_app/static/css');
  const broad = fs.readdirSync(root, { recursive: true }).filter(file => file.endsWith('.css')).flatMap((file) => {
    const css = fs.readFileSync(path.join(root, file), 'utf8').replace(/\/\*[^]*?\*\//g, '');
    return [...css.matchAll(/([^{};]+)\{/g)].flatMap(([, selectors]) => selectors.split(','))
      .filter(selector => /[~+][^~+]*\s\*\s*$/.test(selector)).map(selector => `${file}: ${selector.trim()}`);
  });
  assert.deepEqual(broad, []);
});

test('the search box\'s key of a name is the server\'s: the shared examples give the same keys', () => {
  const { context } = queueContext();
  const { keys } = JSON.parse(read('tests/fixtures/edits-queue-search-keys.json'));
  assert.ok(keys.length >= 10);
  for (const [name, key] of keys) assert.equal(vm.runInContext('editsQueueSearchKey', context)(name), key, name);
});

test('a search reads the queue once with the typed words, lists what it found, and switches the whole queue\'s buttons off', async () => {
  const found = { section: 'all', write_count: 7, settings: APPLIED.settings, partial: false, writes_enabled: true, sections: { review: { kinds: [], pages: {} },
    applied: { kinds: [{ kind: 'case', albums: 1, rows: 1 }], pages: { case: { albums: [{ ...ALBUM, rows: [CASE_ROW] }], next_after: null } } } } };
  const { context, detail, requests } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=all&query=sail%20out': { status: 200, body: found } });
  await context.loadUtilityEditsQueue(true);
  requests.length = 0;

  await context.searchEditsQueue('  sail   out ');

  assert.deepEqual(requests.map(([, url]) => url).filter((url) => url.includes('/corrections/')),
    ['/api/musicbrainz/corrections/edits?section=all&query=sail%20out'], 'one read, with the words as typed and single spaces');
  const html = detail.innerHTML;
  assert.match(text(html), /Case only 1 album, 1 change/);
  assert.doesNotMatch(text(html), /Edition or version suffix/, 'kinds with nothing found are not listed');
  assert.match(html, /data-edits-queue-search/, 'the search box keeps its place');
  for (const action of ['data-edits-queue-top-action="undo"', 'data-edits-queue-clear-applied']) {
    assert.match(html, new RegExp(`<button[^>]*${action}[^>]*disabled|<button[^>]*disabled[^>]*${action}`), `${action} is off during a search`);
  }
  // Write to files writes the whole queue: off while only a part is listed, and it says how to go on.
  assert.match(html, /data-edits-queue-write-slot title="Clear the search, or select the changes to write\."><button[^>]*disabled[^>]*><span[^>]*>Write to files \(7\)</);
  // The same words again read nothing.
  requests.length = 0;
  assert.equal(context.searchEditsQueue('sail out'), null);
  assert.deepEqual(requests, []);
});

test('words of one or two letters alone search nothing and say nothing: the whole queue stays; beside a longer word they are sent', async () => {
  const found = { section: 'all', write_count: 7, settings: APPLIED.settings, partial: false, sections: { review: { kinds: [], pages: {} },
    applied: { kinds: [{ kind: 'case', albums: 1, rows: 1 }], pages: { case: { albums: [{ ...ALBUM, rows: [CASE_ROW] }], next_after: null } } } } };
  const { context, detail, requests } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=all&query=k9%20sail': { status: 200, body: found } });
  await context.loadUtilityEditsQueue(true);
  const whole = text(detail.innerHTML);
  requests.length = 0;

  assert.equal(context.searchEditsQueue('k9 a'), null);
  assert.deepEqual(requests, [], 'no read: such a search would read every change');
  assert.equal(text(detail.innerHTML), whole, 'the whole queue stays, with no message');

  await context.searchEditsQueue('k9 - sail');
  assert.deepEqual(requests.map(([, url]) => url).filter((url) => url.includes('/corrections/')),
    ['/api/musicbrainz/corrections/edits?section=all&query=k9%20sail']);
});

const FILTER_CHOICES = [{ key: 'pending', states: ['state_pending'], left: [] }, { key: 'to_write', states: ['state_applied'], left: ['state_applied'] },
  { key: 'applied', states: ['state_applied'], left: [] }, { key: 'undone', states: ['state_undone'], left: [] }];
const filteredQueue = (rows, extra = {}) => ({ status: 200, body: { section: 'all', write_count: 7, settings: APPLIED.settings, states_ready: true,
  choices: FILTER_CHOICES, sections: { review: { kinds: [], pages: {} }, applied: { kinds: rows ? [{ kind: 'case', albums: null, rows }] : [],
    pages: rows ? { case: { albums: [{ ...ALBUM, rows: [CASE_ROW] }], next_after: null } } : {} } }, ...extra } });
const openedWithFilter = async (extra = {}) => {
  const url = 'GET /api/musicbrainz/corrections/edits?section=all';
  const page = queueContext({ [url]: filteredQueue(1), [`${url}&states=state_applied`]: filteredQueue(1),
    [`${url}&states=state_undone`]: filteredQueue(0), [`${url}&states=state_applied&left=state_applied`]: filteredQueue(1), ...extra });
  await page.context.loadUtilityEditsQueue(true);
  page.requests.length = 0;
  return page;
};

test('a filter reads only its changes, puts no line over the list, and its two buttons decide only what it shows', async () => {
  const { context, requests, detail } = await openedWithFilter({
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { run: null } } });
  await context.setEditsQueueFilter({ states: ['applied'] });
  assert.deepEqual(requests.map(([method, url]) => [method, url]), [['GET', '/api/musicbrainz/corrections/edits?section=all&states=state_applied']]);
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-filtered|Clear filter/);
  assert.match(text(detail.innerHTML), /Case only 1 change /, 'how many albums it holds is not known');
  assert.match(text(context.buildEditsQueueTopActionsHtml()), /^Undo all shown Clear applied$/);

  await context.decideEditsQueueTop('undo');
  const [, , body] = requests.find(([method]) => method === 'POST');
  assert.equal(JSON.stringify(body), JSON.stringify({ all: true, filter: { states: ['state_applied'], left: [], kinds: [] } }));
  // Nothing was left to decide, so no run started: the list is read again, with no progress over it.
  assert.equal(requests.at(-1)[0], 'GET');
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-deciding/);
});

test('a waiting change undone while the filter shows Undone too keeps its place as an undone one, with no read of the whole queue', async () => {
  const url = '/api/musicbrainz/corrections/edits?section=all&states=state_pending,state_undone';
  const page = (section, state) => ({ sections: { review: { kinds: [], pages: {} }, applied: { kinds: [], pages: {} },
    [section]: { kinds: [{ kind: 'case', albums: null, rows: 1 }],
      pages: { case: { albums: [{ ...ALBUM, rows: [{ ...CASE_ROW, state }] }], next_after: null } } } } });
  let stored = filteredQueue(1, page('review', 'pending'));
  const { context, requests } = await openedWithFilter({
    'POST /api/musicbrainz/corrections/rows/undo': { status: 200, body: { decided: 1 } } });
  context.fetch = ((ask) => (asked, options = {}) => {
    if (options.method === 'POST') stored = filteredQueue(1, page('review', 'undone'));
    const name = decodeURIComponent(String(asked));
    // The whole read, and the read of the counts that follows a decision.
    if (options.method === 'POST' || !name.startsWith('/api/musicbrainz/corrections/edits?section=all')
      || !name.endsWith('&states=state_pending,state_undone')) return ask(asked, options);
    requests.push(['GET', name]);
    return Promise.resolve({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(stored.body)) });
  })(context.fetch);
  await context.setEditsQueueFilter({ states: ['pending', 'undone'] });
  const listed = () => vm.runInContext('editsQueueListedRows().map((row) => [row.section, row.state])', context);
  assert.equal(JSON.stringify(listed()), JSON.stringify([['review', 'pending']]));
  await context.decideEditsQueueRows('undo', vm.runInContext('editsQueueListedRows()', context));
  assert.equal(JSON.stringify(listed()), JSON.stringify([['review', 'undone']]));
  assert.equal(requests.filter(([, name]) => name === url).length, 1, 'the whole queue is not read again');
});

test('under a filter, a decision on a part of a joined artist change keeps the decided row where it stood after the queue is read again', async () => {
  const url = '/api/musicbrainz/corrections/edits?section=all&states=state_pending';
  const queue = (album) => ({ section: 'all', write_count: 0, settings: APPLIED.settings, states_ready: true, choices: FILTER_CHOICES,
    sections: { applied: { kinds: [], pages: {} }, review: { kinds: [{ kind: 'track_artist_renamed', albums: 1, rows: album.rows.length }],
      pages: { track_artist_renamed: { albums: [album], next_after: null } } } } });
  // The album artist and two tracks' artists change alike: three rows of one kind, the album artist first.
  const pair = artistPair(false);
  const album = { ...pair, rows: pair.rows.slice(0, 3).map((row) => ({ ...row, kind: 'track_artist_renamed' })) };
  let stored = queue(album);
  const { context, requests } = await openedWithFilter({
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 1 } } });
  context.fetch = ((ask) => (asked, options = {}) => {
    // Once decided, the waiting changes are the two others: the filter lists the approved one no longer.
    if (options.method === 'POST') stored = queue({ ...album, rows: [album.rows[0], album.rows[2]] });
    const name = decodeURIComponent(String(asked));
    if (name !== url) return ask(asked, options);
    requests.push(['GET', name]);
    return Promise.resolve({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(stored.body || stored)) });
  })(context.fetch);
  await context.setEditsQueueFilter({ states: ['pending'] });
  const listed = () => vm.runInContext('editsQueueListedRows().map((row) => [row.field, row.track_number, row.state])', context);
  assert.equal(JSON.stringify(listed()), JSON.stringify([['album_artist', 0, 'pending'], ['artist', 1, 'pending'], ['artist', 2, 'pending']]));
  const reads = requests.filter(([, name]) => name === url).length;
  await context.decideEditsQueueRows('approve', [vm.runInContext('editsQueueListedRows()[1]', context)]);
  assert.equal(requests.filter(([, name]) => name === url).length, reads + 1, 'the queue is read again: the changes part');
  assert.equal(JSON.stringify(listed()), JSON.stringify([['album_artist', 0, 'pending'], ['artist', 1, 'approved'], ['artist', 2, 'pending']]),
    'the approved row keeps its place between the two that wait');
});

test('Write to files writes with no selection only where the filter shows all there is to write, and has no button of the filter beside it', async () => {
  const { context, detail } = await openedWithFilter();
  vm.runInContext('editsQueueWrite.enabled = true', context);
  const write = () => context.buildEditsQueueWriteButtonHtml(true);
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-to-be-written|Show only the changes to be written/);
  await context.setEditsQueueFilter({ states: ['applied'] });
  assert.match(write(), /title="Clear the filter, or select the changes to write\."/);
  await context.setEditsQueueFilter({ states: ['to_write'] });
  assert.doesNotMatch(write(), /title=/);
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-to-be-written|Show all changes/);
});

test('a filter that finds nothing says so without a line of its own, with nothing to decide', async () => {
  const { context, detail } = await openedWithFilter();
  await context.setEditsQueueFilter({ states: ['undone'] });
  assert.doesNotMatch(detail.innerHTML, /data-edits-queue-filtered|Clear filter/);
  assert.match(text(detail.innerHTML), /No matching changes\./);
  assert.match(context.buildEditsQueueTopActionsHtml(), /disabled[^>]*data-edits-queue-top-action="undo"|data-edits-queue-top-action="undo"[^>]*disabled/);
});

test('"Selected" shows the selected changes alone, asks nothing, and ends with the selection', async () => {
  const { context, requests } = queueContext();
  await context.loadUtilityEditsQueue(true);
  requests.length = 0;
  const shown = () => vm.runInContext('(editsQueue.kinds || []).flatMap((group) => editsQueueListRows(group.kind).map((row) => row.id))', context).length;
  const whole = shown();
  vm.runInContext('editsQueue.selected = new Set([editsQueueShownListedRows()[0].id])', context);
  context.pickEditsQueueFilter('states', 'selected');
  assert.ok(whole > 1);
  assert.equal(shown(), 1);
  assert.equal(text(vm.runInContext('buildEditsQueueNoticesHtml()', context)), '');
  vm.runInContext('editsQueue.selected = new Set()', context);
  context.renderUtilityEditsQueue();
  assert.deepEqual([shown(), requests.length], [whole, 0]);
});

test('a selection\'s count stands in its two buttons, with a named reset beside them and no count of its own', async () => {
  const { context, detail } = queueContext();
  await context.loadUtilityEditsQueue(true);
  vm.runInContext('editsQueue.selected = new Set(editsQueueShownListedRows().slice(0, 2).map((row) => row.id))', context);
  const count = vm.runInContext('editsQueueSelectedRows().length', context);
  const top = context.buildEditsQueueTopActionsHtml();
  assert.match(text(top), new RegExp(`Undo selected \\(${count}\\)`));
  assert.doesNotMatch(text(top).replace(/(Approve|Undo) selected \(\d+\)/g, ''), /selected|\d/, 'the count is said in the buttons only');
  assert.match(top, /aria-label="Clear selection"[^>]*data-edits-queue-clear-selection|data-edits-queue-clear-selection[^>]*aria-label="Clear selection"/);
});

test('a search ends the background reads of the kinds below the first screen', async () => {
  const kinds = ['case', 'spacing', 'accents', 'small_edit'];
  const found = { section: 'all', write_count: 7, settings: APPLIED.settings, partial: false, sections: { review: { kinds: [], pages: {} },
    applied: { kinds: [{ kind: 'case', albums: 1, rows: 1 }], pages: { case: { albums: [{ ...ALBUM, rows: [CASE_ROW] }], next_after: null } } } } };
  const { context, detail } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: openedWithKinds(kinds) }, ...kindPageRoutes(kinds.slice(1)),
    'GET /api/musicbrainz/corrections/edits?section=all&query=sail': { status: 200, body: found } });
  const traffic = kindPageTraffic(context);
  let search = null;
  traffic.onFirst = () => { search = context.searchEditsQueue('sail'); };
  const tables = { querySelectorAll: () => [], addEventListener() {}, querySelector: () => null };
  detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? tables : null);
  detail.querySelectorAll = () => [];
  context.installEditsQueueSelection = () => {};
  vm.runInContext("editsQueue.view = 'flat'", context);
  await context.loadUtilityEditsQueue(true);
  await settleEditsQueue();
  await search;
  await settleEditsQueue();
  assert.equal(traffic.seen, 1, 'the read on its way ends; no further kind is asked for');
});

test('while the suggestions are still being updated, a search\'s answer says so above what it found, also above an empty answer', async () => {
  const none = { section: 'all', write_count: 7, settings: APPLIED.settings, partial: false, refreshing: { checked: 3, total: 10 },
    sections: { review: { kinds: [], pages: {} }, applied: { kinds: [], pages: {} } } };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=all&query=lighthouse': { status: 200, body: none } });
  await context.loadUtilityEditsQueue(true);
  await context.searchEditsQueue('lighthouse');
  assert.match(text(detail.innerHTML), /Updating suggestions.*3 of 10 albums.*No matching changes\./);
});

test('a search that finds nothing says so and keeps the search box, and one the server cut short says it shows a part', async () => {
  const none = { section: 'all', write_count: 7, settings: APPLIED.settings, partial: false,
    sections: { review: { kinds: [], pages: {} }, applied: { kinds: [], pages: {} } } };
  const part = { ...none, partial: true, sections: { review: { kinds: [], pages: {} },
    applied: { kinds: [{ kind: 'case', albums: 1, rows: 1 }], pages: { case: { albums: [{ ...ALBUM, rows: [CASE_ROW] }], next_after: null } } } } };
  const { context, detail } = queueContext({
    'GET /api/musicbrainz/corrections/edits?section=all&query=lighthouse': { status: 200, body: none },
    'GET /api/musicbrainz/corrections/edits?section=all&query=the': { status: 200, body: part } });
  await context.loadUtilityEditsQueue(true);

  await context.searchEditsQueue('lighthouse');
  assert.match(text(detail.innerHTML), /No matching changes\./);
  assert.doesNotMatch(text(detail.innerHTML), /Showing only the first matches/, 'said only when the answer was cut at the limit');
  assert.match(detail.innerHTML, /data-edits-queue-search/);
  assert.doesNotMatch(text(detail.innerHTML), /Nothing is waiting for approval/);

  await context.searchEditsQueue('the');
  assert.match(text(detail.innerHTML), /Showing only the first matches.*Type more to narrow the search\./);
});

test('the small text switch is the shared switch with its small size, and the default has none', () => {
  const small = ButtonComponent.renderTextSwitch({ label: 'View', attribute: 'data-view', choice: true, onLabel: 'Grouped', offLabel: 'Flat',
    onValue: 'grouped', offValue: 'flat', on: true, size: 'small' });
  const usual = ButtonComponent.renderTextSwitch({ label: 'View', attribute: 'data-view', choice: true, onLabel: 'Grouped', offLabel: 'Flat', on: true });
  assert.match(small, /class="ui-text-switch ui-text-switch--full ui-text-switch--choice ui-text-switch--small"/);
  assert.doesNotMatch(usual, /ui-text-switch--small/);
  assert.equal(small.replace(' ui-text-switch--small', '').replace(/data-view="(grouped|flat)"/g, ''), usual.replace(/data-view="(on|off)"/g, ''));
});

test('bounded interaction: typing in the Edits Queue search box keeps one timer and reads nothing; its pause reads once and draws what was found, however long the queue is', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const type = async (listedRows) => {
    const counter = createInteractionCounter();
    const rows = Array.from({ length: listedRows }, (_unused, index) => ({ ...CASE_ROW, track_number: index + 1,
      current_value: `song ${index}`, proposed_value: `Song ${index}` }));
    const found = { section: 'all', write_count: listedRows, settings: APPLIED.settings, partial: false, sections: { review: { kinds: [], pages: {} },
      applied: { kinds: [{ kind: 'case', albums: 1, rows: 1 }], pages: { case: { albums: [{ ...ALBUM, rows: [rows[0]] }], next_after: null } } } } };
    const { context, requests } = queueContext({
      'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: { ...APPLIED,
        kinds: [{ kind: 'case', albums: 1, rows: listedRows }], write_count: listedRows } },
      'GET /api/musicbrainz/corrections/edits/case?section=applied&limit=50': { status: 200,
        body: { albums: [{ ...ALBUM, rows }], next_after: null } },
      'GET /api/musicbrainz/corrections/edits?section=all&query=song': { status: 200, body: found },
    });
    // The page's template holds the shared search field; its listeners are the entry under test.
    const handlers = {};
    const input = { value: '', addEventListener: (name, run) => { handlers[name] = run; }, focus() {}, setSelectionRange() {} };
    const box = { cloneNode: () => box, querySelector: (selector) => (selector === 'input[type="search"]' ? input
      : selector.includes('edits-queue-filter') ? null : { addEventListener: (_name, run) => { handlers.submit = run; } }) };
    const getElementById = context.document.getElementById;
    context.document.getElementById = (id) => (id === 'edits-queue-search-template' ? { content: { firstElementChild: box } } : getElementById(id));
    context.clearTimeout = (id) => { context.timers[id - 1] = null; };
    let drawn = '';
    const detail = { get innerHTML() { return drawn; },
      set innerHTML(markup) { drawn = markup; counter.count('domMutations'); counter.count('markupBytes', markup.length); },
      querySelector: (selector) => { counter.count('domQueries'); return selector === '[data-edits-queue-search]' ? { append() {} } : null; },
      querySelectorAll: (selector) => {
        counter.count('domQueries');
        assert.equal(selector, '.edits-queue-top-actions, .edits-queue-tables');
        return [{ setAttribute: (name) => held.push(name) }];
      } };
    const held = [];
    context.getUtilityModalElements = () => ({ overlay: {}, detail, list: {}, sidebarLabel: {} });
    await context.loadUtilityEditsQueue(true);
    assert.deepEqual(Object.keys(handlers).sort(), ['input', 'keydown', 'submit']);
    const sent = requests.length;
    const typing = await counter.measure(async () => {
      for (const typed of ['s', 'so', 'son', 'song']) {
        input.value = typed;
        handlers.input();
      }
      counter.count('timers', context.timers.filter(Boolean).length);
      counter.count('requests', requests.length - sent);
    });
    assert.deepEqual([typing.timers, typing.requests, typing.domMutations], [1, 0, 0], 'four letters: one pending read, nothing read or drawn');
    const measured = await counter.measure(async () => {
      await context.timers.filter(Boolean).at(-1)();
      counter.count('requests', requests.length - sent);
      counter.count('timers', context.timers.filter(Boolean).length - 1);
    });
    assert.match(text(drawn), /Case only 1 album, 1 change/);
    assert.deepEqual(held, ['inert'], 'the list of the search before cannot be acted on until the found one is drawn');
    return measured;
  };
  await measureScalePair({
    id: 'js:runtime/musicbrainz-corrections.js#editsQueueSearchBox',
    small: 1,
    large: 500,
    run: type,
    budgets: { requests: 1, timers: 0, domMutations: 1, domQueries: 3, markupBytes: 6500 },
    // Write to files' count is the whole queue's: its digits are the only bytes that differ.
    growth: { metric: 'markupBytes', largeMinusSmallMax: 8 },
  });
});

// The first pages of the kinds the opening left out, as the page asks for them: each request of a kind's page is
// counted while it is on its way, and ``hold`` keeps one kind's answer back until it is released.
function kindPageTraffic(context, { hold = null } = {}) {
  const real = context.fetch;
  const traffic = { flying: 0, most: 0, release: () => {}, onFirst: null, seen: 0 };
  const gate = hold ? new Promise((resolve) => { traffic.release = resolve; }) : null;
  context.fetch = async (url, options) => {
    const kind = String(url).match(/\/corrections\/edits\/(\w+)\?/)?.[1];
    if (!kind) return real(url, options);
    traffic.flying += 1;
    traffic.most = Math.max(traffic.most, traffic.flying);
    traffic.seen += 1;
    if (traffic.seen === 1) traffic.onFirst?.();
    try {
      if (kind === hold) await gate;
      return await real(url, options);
    } finally {
      traffic.flying -= 1;
    }
  };
  return traffic;
}
const settleEditsQueue = async () => { for (let turn = 0; turn < 60; turn += 1) await new Promise((resolve) => setImmediate(resolve)); };
// Lets the pauses between a failed page read and its next try end, until none is left.
const runEditsQueuePauses = async (context) => {
  await settleEditsQueue();
  for (let pause = 0; context.timers.length && pause < 10; pause += 1) {
    context.timers.splice(0).forEach((run) => run());
    await settleEditsQueue();
  }
};
const kindPage = (key) => ({ albums: [{ ...ALBUM, album_key: key, album_title: `Album ${key}`, rows: [{ ...CASE_ROW, kind: key }] }], next_after: null });
const kindPageUrl = (kind) => `/api/musicbrainz/corrections/edits/${kind}?section=applied&limit=50`;
const openedWithKinds = (kinds) => ({ section: 'all', write_count: 7, settings: APPLIED.settings, sections: { review: { kinds: [], pages: {} },
  applied: { kinds: kinds.map((kind) => ({ kind, albums: 1, rows: 1 })), pages: FIRST_PAGES.applied } } });
const kindPageRoutes = (kinds) => Object.fromEntries(kinds.map((kind) => [`GET ${kindPageUrl(kind)}`, { status: 200, body: kindPage(kind) }]));

test('the queue opens with its first screen\'s kinds, then every other open kind fills in by itself: one read at a time, a kind in view first, a collapsed one never', async () => {
  const { context, detail, requests } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: openedWithKinds(['case', 'spacing', 'accents', 'small_edit', 'punctuation']) },
    ...kindPageRoutes(['spacing', 'accents', 'small_edit', 'punctuation']) });
  const traffic = kindPageTraffic(context);
  // The place of "small_edit" is on screen as soon as it is watched.
  context.IntersectionObserver = class {
    constructor(seen) { this.seen = seen; }
    observe(place) { if (place.getAttribute() === 'small_edit') this.seen([{ isIntersecting: true, target: place }], this); }
    disconnect() {}
  };
  const tables = { querySelectorAll: () => [], addEventListener() {}, querySelector: (selector) => {
    const kind = selector.match(/^\[data-edits-queue-kind-body="(\w+)"\]$/)?.[1];
    return kind ? { getAttribute: () => kind } : null;
  } };
  detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? tables : null);
  context.installEditsQueueSelection = () => {};
  // Collapsed while the first read is on its way: by its turn it is no longer an open kind.
  traffic.onFirst = () => vm.runInContext("editsQueue.collapsed.add('punctuation')", context);

  await context.loadUtilityEditsQueue(true);
  assert.match(text(detail.innerHTML), /Spacing only 1 album, 1 change/, 'a kind not read yet shows its heading and counts at once');
  await settleEditsQueue();

  const asked = requests.map(([, url]) => url).filter((url) => /\/edits\/\w+\?/.test(url));
  assert.equal(JSON.stringify(asked), JSON.stringify(['small_edit', 'spacing', 'accents'].map(kindPageUrl)),
    'the kind in view first, then the order shown; each once; the collapsed kind not at all');
  assert.equal(traffic.most, 1, 'never two reads at once');
  for (const kind of ['small_edit', 'spacing', 'accents']) assert.match(text(detail.innerHTML), new RegExp(`Album ${kind}`));
});

test('the queue read again keeps the rows it shows of the kinds below its first screen until their own new ones arrive', async () => {
  const kinds = ['case', 'spacing', 'accents'];
  const routes = { [`GET ${QUEUE_URL}`]: { status: 200, body: openedWithKinds(kinds) }, ...kindPageRoutes(kinds.slice(1)) };
  const { context, detail, requests } = queueContext(routes);
  const tables = { querySelectorAll: () => [], addEventListener() {}, querySelector: () => null };
  detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? tables : null);
  context.installEditsQueueSelection = () => {};
  await context.loadUtilityEditsQueue(true);
  await settleEditsQueue();
  assert.match(text(detail.innerHTML), /Album spacing[\s\S]*Album accents/);

  // Opened again: every state the page draws still lists both kinds, first with the rows shown before.
  const drawn = [];
  let html = detail.innerHTML;
  Object.defineProperty(detail, 'innerHTML', { configurable: true, get: () => html, set: (value) => { html = value; drawn.push(text(value)); } });
  const changed = kindPage('spacing');
  changed.albums[0].album_title = 'Album spacing anew';
  routes[`GET ${kindPageUrl('spacing')}`].body = changed;
  requests.length = 0;
  await context.loadUtilityEditsQueue(true, { render: false });
  await settleEditsQueue();
  assert.ok(drawn.length > 1);
  drawn.forEach((shown) => {
    assert.match(shown, /Album spacing[\s\S]*Album accents/, 'the shown rows stay');
    assert.doesNotMatch(shown, /Loading/);
  });
  assert.match(drawn.at(-1), /Album spacing anew/, 'and give way to the new ones');
  assert.doesNotMatch(drawn.at(-1), /Album spacing(?! anew)/, 'never beside them');
  assert.equal(JSON.stringify(requests.map(([, url]) => url).filter((url) => /\/edits\/\w+\?/.test(url))),
    JSON.stringify(kinds.slice(1).map(kindPageUrl)), 'each kind is read again once');

  // A kind the new answer no longer lists leaves at once, and a search never lists rows from before it.
  routes[`GET ${QUEUE_URL}`].body = openedWithKinds(['case', 'spacing']);
  await context.loadUtilityEditsQueue(true, { render: false });
  assert.doesNotMatch(text(detail.innerHTML), /Album accents/);
  await settleEditsQueue();
  vm.runInContext("editsQueue.query = 'lantern'", context);
  context.applyEditsQueueCounts(openedWithKinds(['case', 'spacing']));
  assert.equal(vm.runInContext("Object.keys(editsQueue.pages).join()", context), 'applied:case');
});

// "Approve selected (N)" and "Undo selected (N)" act on the selection, so its ranges follow the list as it is shown.
test('a range in the Edits Queue runs through every loaded change of the open kinds, as the list shows them', async () => {
  const { context } = queueContext({});
  vm.runInContext(`
    const change = (kind, index) => ({ id: kind + index, album_key: 'album ' + index, album_title: 'Album ' + index, artist_name: 'Glass Orchard',
      field: 'title', disc_number: 1, track_number: 1, track_title: 'song', current_value: kind + index, proposed_value: 'Song ' + index, kind,
      section: 'applied', state: 'applied' });
    editsQueue.kinds = ['case', 'spacing', 'accents'].map((kind) => ({ kind, sections: ['applied'] }));
    editsQueue.pages = Object.fromEntries(editsQueue.kinds.map(({ kind }) => ['applied:' + kind, { rows: [0, 1, 2].map((index) => change(kind, index)), nextAfter: null }]));
    editsQueue.collapsed = new Set(['spacing']);`, context);
  const order = () => vm.runInContext('JSON.stringify(editsQueueRowOrder())', context);
  assert.equal(order(), JSON.stringify(['case0', 'case1', 'case2', 'accents0', 'accents1', 'accents2']), 'a closed kind shows no change to select');
  vm.runInContext("editsQueue.view = 'flat'", context);
  assert.equal(order(), vm.runInContext("JSON.stringify(editsQueueListRows('flat').map((row) => row.id))", context));
  assert.equal(JSON.parse(order()).length, 9);

  // The queue gives its selection that order.
  vm.runInContext(`TrackSelectionController = class { constructor(root, options) { this.options = options; } sync() {} };
    installEditsQueueSelection({});`, context);
  assert.equal(vm.runInContext('JSON.stringify(editsQueue.selection.options.rowOrder())', context), order());
});

// "case" has read 2 of its `waiting` changes waiting for approval and 2 of its `applied` ones, "spacing" none yet, and
// "accents", below them, all 3.
const SEEN = '[31, "2026-12-27T10:00:00+00:00"]';
const SEEN_PARAM = `&seen=${encodeURIComponent(SEEN)}`;
function partlyReadQueue({ waiting = 6, applied = 85000, spacing = 400, routes = {} } = {}) {
  const loaded = queueContext(routes);
  loaded.context.waiting = waiting;
  loaded.context.applied = applied;
  loaded.context.spacing = spacing;
  vm.runInContext(`
    const change = (section, kind, index) => { const row = { album_key: kind + ' album ' + index, album_title: 'Album ' + index,
      artist_name: 'Glass Orchard', field: 'title', disc_number: 1, track_number: 1, track_title: 'song', current_value: 'song ' + index,
      proposed_value: 'Song ' + index, kind, section, state: section === 'review' ? 'pending' : 'applied', mode: section === 'review' ? 'review' : 'auto' };
      return { ...row, id: editsQueueRowId(row) }; };
    const changes = (section, kind, numbers) => numbers.map((index) => change(section, kind, index));
    editsQueue.sections = { review: [{ kind: 'case', albums: waiting, rows: waiting }],
      applied: [{ kind: 'case', albums: applied, rows: applied }, { kind: 'spacing', albums: spacing, rows: spacing }, { kind: 'accents', albums: 3, rows: 3 }] };
    mergeEditsQueueKinds();
    editsQueue.pages = { 'review:case': { rows: changes('review', 'case', [0, 1]), nextAfter: '["a","1"]' },
      'applied:case': { rows: changes('applied', 'case', [10, 11]), nextAfter: '["b","11"]' },
      'applied:accents': { rows: changes('applied', 'accents', [20, 21, 22]), nextAfter: null } };
    editsQueue.collapsed = new Set();
    editsQueue.seen = ${JSON.stringify(SEEN)};
    // The mounted lists: a page that arrives goes into its kind's, and the queue is not drawn anew.
    ['case', 'spacing', 'accents'].forEach((kind) => editsQueue.lists.set(kind, { render() {}, moved() {}, dispose() {} }));
    installEditsQueueSelection({ querySelectorAll: () => [], addEventListener() {}, removeEventListener() {}, closest: () => null });
    const shiftClick = (from, to) => { editsQueue.selection.clear(); editsQueue.selection.toggle(from.id); editsQueue.selection.selectRange(from.id, to.id); };`, loaded.context);
  const run = (code) => vm.runInContext(code, loaded.context);
  const rows = (key) => `editsQueue.pages['${key}'].rows`;
  return { ...loaded, run, rows, top: () => text(run('buildEditsQueueTopActionsHtml()')) };
}

test('a Shift-click selects every change between its clicks, those not read yet too, and reads nothing for it', async () => {
  const { run, rows, top, requests } = partlyReadQueue();
  const spent = requests.length;

  run(`shiftClick(${rows('applied:case')}[1], ${rows('applied:accents')}[1])`);
  // One of "case", its 84,998 not read, all 400 of "spacing", two of "accents".
  assert.match(top(), /Undo selected \(85401\)/);
  assert.doesNotMatch(top(), /Approve/, 'nothing between them waits for approval');

  run(`shiftClick(${rows('review:case')}[1], ${rows('applied:case')}[0])`);
  // One waiting, the 4 waiting not read, one applied.
  assert.match(top(), /Approve selected \(5\) Undo selected \(6\)/);
  run(`shiftClick(${rows('applied:case')}[0], ${rows('applied:case')}[1])`);
  assert.match(top(), /Undo selected \(2\)/, 'nothing unread lies between two neighbours');

  // A closed kind shows none of its changes, so none is taken.
  run("editsQueue.collapsed.add('spacing')");
  run(`shiftClick(${rows('applied:case')}[1], ${rows('applied:accents')}[0])`);
  assert.match(top(), /Undo selected \(85000\)/);
  assert.equal(requests.length, spent, 'the click itself asks the server nothing');
});

test('bounded interaction: a Shift-click over a kind with unread changes costs the same whatever it holds', () => {
  const measured = [100, 85000].map((applied) => {
    const { run, rows, requests } = partlyReadQueue({ applied });
    const spent = requests.length;
    run(`shiftClick(${rows('review:case')}[0], ${rows('applied:accents')}[2])`);
    return { order: run('editsQueueRowOrder().length'), selected: run('editsQueue.selected.size'), requests: requests.length - spent };
  });
  assert.deepEqual(measured[0], { order: 10, selected: 10, requests: 0 });
  assert.deepEqual(measured[1], measured[0]);
});

test('a change stored after the queue was read arrives unselected and counts for nothing', async () => {
  const album = (index, late) => ({ ...ALBUM, album_key: `later ${index}`, rows: [{ ...CASE_ROW, proposed_value: `Later ${index}`, ...(late ? { late } : {}) }] });
  const url = `/api/musicbrainz/corrections/edits/case?section=review&after=%5B%22a%22%2C%221%22%5D&limit=50&seen=${encodeURIComponent(SEEN)}`;
  const { run, rows, top } = partlyReadQueue({ routes: { [`GET ${url}`]: { status: 200, body: { albums: [album(1), album(2, true)], next_after: '["c","31"]' } } } });
  run(`shiftClick(${rows('review:case')}[1], ${rows('applied:case')}[0])`);
  assert.match(top(), /Approve selected \(5\)/);

  await run("loadEditsQueueKindPage('review', 'case', { more: true })");
  assert.match(top(), /Approve selected \(5\)/);
  assert.equal(run(`${rows('review:case')}.map((row) => editsQueue.selected.has(row.id)).join()`), 'false,true,true,false');
});

test('a page of a kind selected to its end arrives selected, and the count stays', async () => {
  const page = { albums: [30, 31].map((index) => ({ ...ALBUM, album_key: `later ${index}`, rows: [{ ...CASE_ROW, proposed_value: `Later ${index}` }] })) };
  const url = '/api/musicbrainz/corrections/edits/case?section=applied&after=%5B%22b%22%2C%2211%22%5D&limit=50' + SEEN_PARAM;
  const partly = partlyReadQueue({ routes: { [`GET ${url}`]: { status: 200, body: { ...page, next_after: '["c","31"]' } },
    ['GET /api/musicbrainz/corrections/edits/case?section=applied&after=%5B%22c%22%2C%2231%22%5D&limit=50' + SEEN_PARAM]: { status: 200, body: { albums: [], next_after: null } } } });
  const { run, rows, top } = partly;
  run(`shiftClick(${rows('applied:case')}[0], ${rows('applied:accents')}[2])`);
  assert.match(top(), /Undo selected \(85403\)/);

  await run("loadEditsQueueKindPage('applied', 'case', { more: true })");
  assert.match(top(), /Undo selected \(85403\)/);
  assert.equal(run(`${rows('applied:case')}.every((row) => editsQueue.selected.has(row.id))`), true, 'the arrived rows show as selected');
  // One of them taken out again leaves the rest selected.
  run(`editsQueue.selection.toggle(${rows('applied:case')}[3].id)`);
  assert.match(top(), /Undo selected \(85402\)/);
  // Without that selection a page arrives unselected.
  run('editsQueue.selection.clear()');
  await run("loadEditsQueueKindPage('applied', 'case', { more: true })");
  assert.equal(run('editsQueue.selected.size'), 0);
});

test('Undo and Approve of such a selection decide the read changes, then hand each unread rest to one background run', async () => {
  const run = { action: 'undo', checked: 0, total: 85401, running: true, failed: false };
  const routes = { 'POST /api/musicbrainz/corrections/rows/undo': { status: 202, body: { run } },
    'POST /api/musicbrainz/corrections/rows/approve': { status: 202, body: { run: { ...run, action: 'approve' } } } };
  const undone = partlyReadQueue({ routes });
  undone.run(`shiftClick(${undone.rows('applied:case')}[1], ${undone.rows('applied:accents')}[1])`);
  await undone.run("decideEditsQueueTop('undo')");
  const sent = undone.requests.filter(([method]) => method === 'POST').map(([, url, body]) => [url.split('/').at(-1), body]);
  assert.deepEqual(sent.map(([action, body]) => [action, body.section, body.rows?.length, body.rests, body.seen]), [
    ['undo', 'applied', 3, undefined, undefined],
    ['undo', undefined, undefined, [{ section: 'applied', kind: 'case', after: '["b","11"]', before: 1, changes: 84998 },
      { section: 'applied', kind: 'spacing', after: null, before: 0, changes: 400 }], SEEN]]);
  assert.equal(undone.run('editsQueue.deciding.total'), 85401, 'the queue shows how far the run is');
  assert.equal(undone.run('editsQueue.selected.size'), 0);

  const approved = partlyReadQueue({ routes });
  approved.run(`shiftClick(${approved.rows('review:case')}[1], ${approved.rows('applied:accents')}[1])`);
  await approved.run("decideEditsQueueTop('approve')");
  const asked = approved.requests.filter(([method]) => method === 'POST').map(([, , body]) => body);
  assert.deepEqual(asked.map((body) => [body.section, body.rows?.length, body.rests, body.seen]), [
    ['review', 1, undefined, undefined],
    [undefined, undefined, [{ section: 'review', kind: 'case', after: '["a","1"]', before: 1, changes: 4 }], SEEN]],
  'only what waits for approval is approved');

  // An undone waiting change leaves its kind: the page knows one less before the rest.
  const left = partlyReadQueue({ routes });
  left.run(`shiftClick(${left.rows('review:case')}[1], ${left.rows('applied:accents')}[1])`);
  await left.run("decideEditsQueueTop('undo')");
  assert.deepEqual(left.requests.filter(([method]) => method === 'POST').at(-1)[2].rests.map((rest) => rest.before), [1, 0, 0]);
});

test('Write to files of a selection reads its unread changes first within its limit, and past the limit reads nothing', async () => {
  const later = { albums: [{ ...ALBUM, album_key: 'later', rows: [{ ...CASE_ROW, state: 'applied', proposed_value: 'Later' }] }], next_after: null };
  const url = '/api/musicbrainz/corrections/edits/case?section=applied&after=%5B%22b%22%2C%2211%22%5D&limit=50' + SEEN_PARAM;
  const few = partlyReadQueue({ applied: 3, routes: { [`GET ${url}`]: { status: 200, body: later } } });
  few.run("editsQueueWrite.enabled = true; editsQueue.collapsed.add('spacing')");
  few.run(`shiftClick(${few.rows('applied:case')}[1], ${few.rows('applied:accents')}[0])`);
  await few.run('startEditsQueueWrite()');
  assert.equal(few.requests.find(([method, path]) => method === 'POST' && path.endsWith('/write'))[2].rows.length, 3);

  // One of them cannot be read: nothing is written, and the pressed button says so.
  const refused = partlyReadQueue({ applied: 3, routes: { [`GET ${url}`]: { status: 503, body: { detail: 'Refused' } } } });
  refused.run("editsQueueWrite.enabled = true; editsQueue.collapsed.add('spacing')");
  refused.run(`shiftClick(${refused.rows('applied:case')}[1], ${refused.rows('applied:accents')}[0])`);
  const pressed = refused.run('startEditsQueueWrite()');
  await runEditsQueuePauses(refused.context);
  await pressed;
  assert.equal(refused.requests.some(([method]) => method === 'POST'), false);
  assert.match(refused.toasts.at(-1)[1], /could not be loaded, so nothing was written/);

  const many = partlyReadQueue();
  many.run('editsQueueWrite.enabled = true');
  many.run(`shiftClick(${many.rows('applied:case')}[1], ${many.rows('applied:accents')}[0])`);
  const spent = many.requests.length;
  await many.run('startEditsQueueWrite()');
  assert.equal(many.requests.length, spent);
  assert.match(many.toasts.at(-1)[1], /Select at most 500 changes to write/);
});

test('the flat view fills the same way, and the chain ends when the Edits Queue is left', async () => {
  const kinds = ['case', 'spacing', 'accents', 'small_edit'];
  const flat = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: openedWithKinds(kinds) }, ...kindPageRoutes(kinds.slice(1)) });
  const flatTraffic = kindPageTraffic(flat.context);
  const tables = { querySelectorAll: () => [], addEventListener() {}, querySelector: () => null };
  flat.detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? tables : null);
  flat.context.installEditsQueueSelection = () => {};
  vm.runInContext("editsQueue.view = 'flat'", flat.context);
  await flat.context.loadUtilityEditsQueue(true);
  await settleEditsQueue();
  assert.equal(JSON.stringify(flat.requests.map(([, url]) => url).filter((url) => /\/edits\/\w+\?/.test(url))),
    JSON.stringify(kinds.slice(1).map(kindPageUrl)));
  assert.equal(flatTraffic.most, 1, 'never two reads at once');
  assert.match(text(flat.detail.innerHTML), /Album accents/);

  const left = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: openedWithKinds(kinds) }, ...kindPageRoutes(kinds.slice(1)) });
  const leftTraffic = kindPageTraffic(left.context);
  leftTraffic.onFirst = () => vm.runInContext("state.utility.activeTab = 'rules'", left.context);
  left.detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? tables : null);
  left.context.installEditsQueueSelection = () => {};
  vm.runInContext("editsQueue.view = 'flat'", left.context);
  await left.context.loadUtilityEditsQueue(true);
  await settleEditsQueue();
  assert.equal(leftTraffic.seen, 1, 'the read on its way ends; no further kind is asked for');
});

// The Flat view's own pages: `pages` answers its reads in turn, each given as [album key, artist, title] entries.
function flatQueue(pages, { ready = true } = {}) {
  const opened = { ...openedWithKinds(['case']), flat_ready: ready };
  opened.sections.applied.kinds = [{ kind: 'case', albums: 9, rows: 9 }];
  const { context, detail, requests, toasts } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: opened } });
  const real = context.fetch;
  const asked = [];
  const answers = { opened, pages: [...pages] };
  context.fetch = async (url, options) => {
    const address = String(url);
    const body = address.includes('/corrections/flat?') ? (() => {
      asked.push(new URL(address, 'http://queue').searchParams);
      const [albums, next] = answers.pages.shift();
      return { albums: albums.map(([key, artist, title]) => ({ ...ALBUM, section: 'applied', album_key: key, artist_name: artist,
        album_title: title, rows: [CASE_ROW] })), next_after: next, reached: false };
    })() : address.includes('/corrections/edits?section=all&collapsed=') ? answers.opened : null;
    return body ? { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(body)) } : real(url, options);
  };
  detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? { querySelectorAll: () => [], addEventListener() {}, querySelector: () => null } : null);
  context.installEditsQueueSelection = () => {};
  vm.runInContext("editsQueue.view = 'flat'", context);
  const listed = () => JSON.parse(vm.runInContext("JSON.stringify(editsQueueListRows('flat').map((row) => row.album_key))", context));
  return { context, detail, requests, toasts, asked, answers, listed };
}

test('Flat reads its own pages in the stored order once it is ready, and names every change of the queue', async () => {
  const flat = flatQueue([[[['b', 'Amber', 'Two'], ['a', 'Zephyr', 'One']], 'cursor-1'], [[['a', 'Aaron', 'One'], ['c', 'Beryl', 'Three']], null]]);
  await flat.context.loadUtilityEditsQueue(true);
  await settleEditsQueue();
  // The order of the pages, never of the shown names: a renamed album's row keeps the place it was stored at.
  assert.deepEqual(flat.listed(), ['b', 'a']);
  assert.match(text(flat.detail.innerHTML), /9 changes/);
  assert.equal(flat.asked[0].get('after'), null);

  // Renamed while the list is read, "a" comes again: the row on screen stays, and it is there once.
  await flat.context.loadEditsQueueFlatMore();
  assert.deepEqual(flat.listed(), ['b', 'a', 'c']);
  assert.equal(flat.asked[1].get('after'), 'cursor-1');
  await flat.context.loadEditsQueueFlatMore();
  assert.equal(flat.asked.length, 2, 'the last page has no next one');
  // What Shift-click takes is what stands between two rows of the list.
  const order = JSON.parse(vm.runInContext('JSON.stringify(editsQueueRowOrder())', flat.context));
  assert.equal(order.length, 3);
  assert.ok(order.every((key) => !key.startsWith('rest:')));
});

test('Flat sorts the loaded changes until its order is stored, and then changes over with the next read', async () => {
  const flat = flatQueue([[[['b', 'Amber', 'Two']], null]], { ready: false });
  await flat.context.loadUtilityEditsQueue(true);
  await settleEditsQueue();
  assert.equal(flat.asked.length, 0);
  const before = flat.listed();
  assert.ok(before.length && !before.includes('b'));

  flat.answers.opened.flat_ready = true;
  const reading = flat.context.loadUtilityEditsQueue(true);
  assert.deepEqual(flat.listed(), before, 'the rows on screen stay until the pages are here');
  await reading;
  await settleEditsQueue();
  assert.deepEqual(flat.listed(), ['b']);
});

test('a Flat list read again keeps its rows until the new pages are here, and one that fails keeps them', async () => {
  const flat = flatQueue([[[['a', 'Amber', 'One'], ['b', 'Beryl', 'Two']], null], [[['b', 'Beryl', 'Two']], null]]);
  await flat.context.loadUtilityEditsQueue(true);
  await settleEditsQueue();
  await flat.context.loadUtilityEditsQueue(true);
  assert.deepEqual(flat.listed(), ['a', 'b']);
  await settleEditsQueue();
  assert.deepEqual(flat.listed(), ['b']);
  // No answer is left: the read fails, once more after a pause, and says so under the list, not in an alert.
  await flat.context.loadUtilityEditsQueue(true);
  await runEditsQueuePauses(flat.context);
  assert.deepEqual(flat.listed(), ['b']);
  assert.equal(flat.asked.length, 4, 'a read that failed to the last is not asked again until the queue is read again');
  assert.equal(flat.toasts.length, 0);
  assert.match(flat.context.buildEditsQueueFlatHtml(), /could not be loaded\.[\s\S]*data-edits-queue-read-again="flat"/);
  // Try again reads it; what fails then says the same in its place, still in no alert.
  void flat.context.readEditsQueueUnreadable('flat');
  await runEditsQueuePauses(flat.context);
  assert.equal(flat.asked.length, 6);
  assert.equal(flat.toasts.length, 0);
  assert.match(flat.context.buildEditsQueueFlatHtml(), /could not be loaded/);
  flat.answers.pages.push([[['c', 'Beryl', 'Three']], null]);
  await flat.context.readEditsQueueUnreadable('flat');
  assert.deepEqual(flat.listed(), ['c']);
  assert.doesNotMatch(flat.context.buildEditsQueueFlatHtml(), /could not be loaded/);
});

test('a kind whose read fails is asked for once more after a pause, without an alert, and the kinds after it are still read', async () => {
  const kinds = ['case', 'spacing', 'accents'];
  const { context, detail, requests, toasts } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: openedWithKinds(kinds) },
    [`GET ${kindPageUrl('spacing')}`]: { status: 500, body: { detail: 'The changes could not be read.' } }, ...kindPageRoutes(['accents']) });
  const tables = { querySelectorAll: () => [], addEventListener() {}, querySelector: () => null };
  detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? tables : null);
  context.installEditsQueueSelection = () => {};
  vm.runInContext("editsQueue.view = 'flat'", context);
  await context.loadUtilityEditsQueue(true);
  await runEditsQueuePauses(context);
  assert.equal(JSON.stringify(requests.map(([, url]) => url).filter((url) => /\/edits\/\w+\?/.test(url))),
    JSON.stringify(['spacing', 'spacing', 'accents'].map(kindPageUrl)));
  assert.deepEqual(toasts, []);
  // Reading on by itself leaves it alone; its own Try again is what asks once more.
  await context.loadEditsQueueKindPage('applied', 'spacing');
  assert.equal(requests.filter(([, url]) => url === kindPageUrl('spacing')).length, 2);
  assert.match(context.buildEditsQueueKindTableHtml({ kind: 'spacing', sections: ['applied'] }),
    /kind-loading hidden>[\s\S]*could not be loaded\.[\s\S]*data-edits-queue-read-again="spacing"/);
});

test('from opening to the rows the queue, a kind still being read and the filter say the same one text', async () => {
  const said = new Set();
  const listen = (html) => (text(html).match(/Loading[^.…]*(?:…|\.\.\.)?/g) || []).forEach((words) => said.add(words));
  const { context, detail } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: openedWithKinds(['case', 'spacing']) }, ...kindPageRoutes(['spacing']) });
  context.installEditsQueueSelection = () => {};
  let html = '';
  let writes = 0;
  Object.defineProperty(detail, 'innerHTML', { configurable: true, get: () => html, set: (value) => { html = value; writes += 1; listen(value); } });
  const opening = context.loadUtilityEditsQueue(true);
  assert.deepEqual([...said], ['Loading the Edits Queue…'], 'the queue as a whole');
  await opening;
  listen(context.buildEditsQueueKindTableHtml({ kind: 'accents', sections: ['applied'] }));
  await settleEditsQueue();
  assert.ok(writes > 1);
  assert.deepEqual([...said], ['Loading the Edits Queue…']);
});

test('Try again waits until every page of its kind has ended: a kind half failed and half still being read says it is loading, and one press reads all that failed', async () => {
  const listed = [{ kind: 'spacing', albums: 1, rows: 1 }];
  const { context, toasts } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: { section: 'all', write_count: 0,
    settings: APPLIED.settings, sections: { review: { kinds: listed, pages: {} }, applied: { kinds: listed, pages: {} } } } } });
  context.installEditsQueueSelection = () => {};
  vm.runInContext("editsQueue.collapsed = new Set(['spacing'])", context);
  await context.loadUtilityEditsQueue(true);
  // The review page is refused at once; the applied page answers only when the test lets it.
  const asked = [];
  const held = [];
  let refuse = true;
  const refusal = { ok: false, status: 503, json: async () => ({ detail: 'MusicBrainz corrections are unavailable.' }) };
  context.fetch = (url) => {
    const section = new URL(String(url), 'http://fixture.test').searchParams.get('section');
    asked.push(section);
    if (!refuse) return Promise.resolve({ ok: true, status: 200, json: async () => kindPage(`${section} album`) });
    return section === 'review' ? Promise.resolve(refusal) : new Promise((answer) => { held.push(() => answer(refusal)); });
  };
  const shown = () => context.buildEditsQueueKindTableHtml({ kind: 'spacing', sections: ['review', 'applied'] });
  void context.loadEditsQueueKindPage('review', 'spacing', { asked: true });
  void context.loadEditsQueueKindPage('applied', 'spacing', { asked: true });
  await runEditsQueuePauses(context);

  // The review page failed twice; the applied page is still on its first try.
  assert.deepEqual(asked, ['review', 'applied', 'review']);
  assert.doesNotMatch(shown(), /read-again|could not be loaded/, 'no Try again while a page of the kind is still being read');
  assert.match(shown(), /data-edits-queue-kind-loading>Loading the Edits Queue…</, 'it says so meanwhile');

  // The applied page fails as well, twice: now the kind says so, once, for both.
  held.shift()();
  await runEditsQueuePauses(context);
  assert.doesNotMatch(shown(), /read-again/, 'nor between its two tries');
  held.shift()();
  await runEditsQueuePauses(context);
  assert.match(shown(), /kind-loading hidden>[\s\S]*could not be loaded\.[\s\S]*data-edits-queue-read-again="spacing"/);
  assert.equal(asked.length, 4);

  // One press reads both pages, and the kind lists both sections' rows.
  refuse = false;
  await context.readEditsQueueUnreadable('spacing');
  assert.deepEqual(asked.slice(4).sort(), ['applied', 'review']);
  assert.doesNotMatch(shown(), /read-again|could not be loaded/);
  assert.deepEqual(JSON.parse(vm.runInContext("JSON.stringify(['review', 'applied'].map((section) => editsQueue.pages[`${section}:spacing`].rows.length))", context)), [1, 1]);
  assert.deepEqual(toasts, []);
});

test('a page read ahead for a kind that left the screen is given up: it holds no turn, and the kind asks again when it is back', async () => {
  const listed = ['left_one', 'left_two', 'shown'].map((kind) => ({ kind, albums: 90, rows: 90 }));
  const next = '["album","album-49"]';
  const pages = Object.fromEntries(listed.map(({ kind }) => [kind, { ...kindPage(kind), next_after: next }]));
  const { context } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: { section: 'all', write_count: 0,
    settings: APPLIED.settings, sections: { review: { kinds: listed, pages }, applied: { kinds: [], pages: {} } } } } });
  const asked = [];
  Object.assign(context, { AbortController, installEditsQueueSelection() {} });
  await context.loadUtilityEditsQueue(true);
  context.fetch = (url, { signal } = {}) => {
    asked.push(String(url).match(/\/edits\/(\w+)\?/)[1]);
    return new Promise((_resolve, reject) => { signal?.addEventListener('abort', () => reject(signal.reason)); });
  };
  const ahead = (kind) => { void context.loadEditsQueueKindMore(kind, { ahead: true }); };
  ['left_one', 'left_two', 'shown'].forEach(ahead);
  await settleEditsQueue();
  assert.deepEqual(asked, ['left_one', 'left_two'], 'two reads at once');

  context.editsQueueKindInView = (kind) => kind === 'shown';
  context.giveUpEditsQueueReadsLeft();
  await settleEditsQueue();
  assert.deepEqual(asked, ['left_one', 'left_two', 'shown'], 'the kind on screen has its turn at once');

  context.editsQueueKindInView = () => true;
  ahead('left_one');
  await settleEditsQueue();
  assert.equal(asked.at(-1), 'left_one', 'no failure is kept for the page given up');
});

test('bounded interaction: the open kinds a render puts on the page, and one the user opens beside them, have two reads on their way at most, however many kinds are open', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const opened = async (openKinds) => {
    const counter = createInteractionCounter();
    const kinds = Array.from({ length: openKinds }, (_unused, index) => `kind_${index}`);
    const listed = [...kinds, 'closed_kind'].map((kind) => ({ kind, albums: 1, rows: 1 }));
    const { context, detail } = queueContext({ [`GET ${countsOnlyUrl('all', ['closed_kind'])}`]: { status: 200, body: { section: 'all',
      write_count: 0, settings: APPLIED.settings, sections: { review: { kinds: listed, pages: {} }, applied: { kinds: listed, pages: {} } } } } });
    const real = context.fetch;
    const traffic = { flying: 0, most: 0, asked: [] };
    context.fetch = async (url, options) => {
      const [, kind, section] = String(url).match(/\/corrections\/edits\/(\w+)\?section=(\w+)/) || [];
      if (!kind) return real(url, options);
      traffic.asked.push(`${section}:${kind}`);
      traffic.flying += 1;
      traffic.most = Math.max(traffic.most, traffic.flying);
      await new Promise((resolve) => setImmediate(resolve));
      traffic.flying -= 1;
      return { ok: true, status: 200, json: async () => kindPage(kind) };
    };
    let said = null;
    // As a browser does: every open <details> a render puts on the page says "toggle".
    const drawn = new Map(listed.map(({ kind }) => [kind, { open: kind !== 'closed_kind', getAttribute: () => kind,
      toggle() { said(this); } }]));
    const tables = { querySelectorAll: (selector) => (selector === '[data-edits-queue-kind-group]' ? [...drawn.values()] : []),
      addEventListener(type, run) { if (type === 'toggle') said = (section) => run({ target: section }); }, querySelector: () => null };
    detail.querySelector = (selector) => (selector === '.edits-queue-tables' ? tables : null);
    context.installEditsQueueSelection = () => {};
    context.toggleEditsQueueKind('closed_kind', false);
    await context.loadUtilityEditsQueue(true);
    const measured = await counter.measure(async () => {
      drawn.forEach((section) => { if (section.open) section.toggle(); });
      const closed = drawn.get('closed_kind');
      closed.open = true;
      closed.toggle();
      for (let turn = 0; turn < 4; turn += 1) await settleEditsQueue();
      counter.count('requests', traffic.most);
    });
    assert.deepEqual([...traffic.asked].sort(), listed.flatMap(({ kind }) => [`applied:${kind}`, `review:${kind}`]).sort(), 'each page once');
    assert.ok(traffic.asked.indexOf('applied:closed_kind') < 4 && traffic.asked.indexOf('review:closed_kind') < 4, 'what the user opened goes first');
    return measured;
  };
  await measureScalePair({
    id: 'js:runtime/musicbrainz-corrections.js#renderUtilityEditsQueue',
    small: 1,
    large: 19,
    run: opened,
    budgets: { requests: 2 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: the background read of a kind draws only its own place and is the only read on its way, however many rows the queue lists', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const filled = async (listedRows) => {
    const counter = createInteractionCounter();
    const rows = Array.from({ length: listedRows }, (_unused, index) => ({ ...CASE_ROW, track_number: index + 1,
      current_value: `song ${index}`, proposed_value: `Song ${index}` }));
    const opened = { section: 'all', write_count: listedRows, settings: APPLIED.settings, sections: { review: { kinds: [], pages: {} },
      applied: { kinds: [{ kind: 'case', albums: 1, rows: listedRows }, { kind: 'spacing', albums: 1, rows: 1 }],
        pages: { case: { albums: [{ ...ALBUM, rows }], next_after: null } } } } };
    const { context, detail, requests } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: opened },
      [`GET ${kindPageUrl('spacing')}`]: { status: 200,
        body: { albums: [{ ...ALBUM, album_key: 'sample', album_title: 'The Sample', rows: [{ ...CASE_ROW, kind: 'spacing' }] }], next_after: null } } });
    const traffic = kindPageTraffic(context, { hold: 'spacing' });
    // The shared virtualized list mounts the rows; here it only keeps the place and takes the rows it is given.
    context.window.ProblematicFilesVirtualList = { visibleBottom: () => 900, keepRoomBelow() {},
      keepPlaceBelow: (_node, change) => change(),
      create: () => { const list = { render: (items) => { list.items = items; }, dispose() {}, reveal() {} }; return list; } };
    context.IntersectionObserver = class { observe() {} disconnect() {} };
    const slot = { closest: () => ({}), set outerHTML(markup) { counter.count('domMutations'); counter.count('markupBytes', markup.length); } };
    const place = { getAttribute: () => 'spacing' };
    const tables = { querySelectorAll: () => [], addEventListener() {},
      querySelector: (selector) => { counter.count('domQueries'); return selector.includes('kind-body="spacing"') ? place : null; } };
    let drawn = '';
    Object.defineProperty(detail, 'innerHTML', { get: () => drawn,
      set: (markup) => { drawn = markup; counter.count('renderCommits'); counter.count('markupBytes', markup.length); } });
    detail.querySelector = (selector) => {
      counter.count('domQueries');
      if (selector === '.edits-queue-tables') return tables;
      return selector.includes('kind-body="spacing"') ? slot : null;
    };
    context.installEditsQueueSelection = () => {};
    // The queue is drawn and the chain's one read is on its way, held; what follows its answer is measured.
    await context.loadUtilityEditsQueue(true);
    assert.equal(traffic.flying, 1);
    const measured = await counter.measure(async () => {
      traffic.release();
      await vm.runInContext("editsQueue.pageReads.get('applied:spacing')", context);
      await settleEditsQueue();
      counter.count('requests', traffic.seen);
    });
    assert.equal(requests.at(-1)[1], kindPageUrl('spacing'));
    assert.equal(traffic.most, 1, 'never two reads at once');
    return measured;
  };
  await measureScalePair({
    id: 'js:runtime/musicbrainz-corrections.js#watchEditsQueueUnreadKinds',
    small: 1,
    large: 500,
    run: filled,
    budgets: { requests: 1, renderCommits: 0, domMutations: 1, domQueries: 3, markupBytes: 1700 },
    growth: { metric: 'markupBytes', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: a kind that a held scroll bar brings onto the screen is listed once, however many rows the queue lists and however often it is crossed', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const reached = async (listedRows) => {
    const counter = createInteractionCounter();
    const rows = Array.from({ length: listedRows }, (_unused, index) => ({ ...CASE_ROW, track_number: index + 1,
      current_value: `song ${index}`, proposed_value: `Song ${index}` }));
    const opened = { section: 'all', write_count: listedRows, settings: APPLIED.settings, sections: { review: { kinds: [], pages: {} },
      applied: { kinds: [{ kind: 'case', albums: 1, rows: listedRows }, { kind: 'spacing', albums: 1, rows: 1 }],
        pages: { case: { albums: [{ ...ALBUM, rows }], next_after: null } } } } };
    const { context, detail, requests } = queueContext({ [`GET ${QUEUE_URL}`]: { status: 200, body: opened },
      [`GET ${kindPageUrl('spacing')}`]: { status: 200,
        body: { albums: [{ ...ALBUM, album_key: 'sample', album_title: 'The Sample', rows: [{ ...CASE_ROW, kind: 'spacing' }] }], next_after: null } } });
    const traffic = kindPageTraffic(context, { hold: 'spacing' });
    const released = [];
    // The scroll bar is held from the start, and the kind stands below the screen.
    context.window.ProblematicFilesVirtualList = { visibleBottom: () => 900, keepRoomBelow() {}, barHeld: () => true,
      afterBarReleased: (change) => released.push(change), keepPlaceBelow: (_node, change) => change(),
      create: () => ({ render() {}, dispose() {}, reveal() {} }) };
    let crossed = null;
    const slot = { closest: () => ({}), getBoundingClientRect: () => ({ top: 5000, bottom: 5040, height: 40 }),
      set outerHTML(markup) { counter.count('domMutations'); counter.count('markupBytes', markup.length); } };
    context.IntersectionObserver = class {
      constructor(callback) { this.callback = callback; }
      observe(node) { if (node === slot) crossed = this.callback; }
      disconnect() {}
    };
    const place = { getAttribute: () => 'spacing', getBoundingClientRect: slot.getBoundingClientRect };
    const tables = { querySelectorAll: () => [], addEventListener() {},
      querySelector: (selector) => (selector.includes('kind-body="spacing"') ? place : null) };
    detail.querySelector = (selector) => {
      if (selector === '.edits-queue-tables') return tables;
      return selector.includes('kind-body="spacing"') ? slot : null;
    };
    context.installEditsQueueSelection = () => {};
    await context.loadUtilityEditsQueue(true);
    traffic.release();
    await vm.runInContext("editsQueue.pageReads.get('applied:spacing')", context);
    await settleEditsQueue();
    assert.equal(typeof crossed, 'function', 'the kind waits for the bar');
    const before = requests.length;
    const measured = await counter.measure(async () => {
      for (let time = 0; time < listedRows; time += 1) crossed([{ isIntersecting: false }]);
      crossed([{ isIntersecting: true }]);
      crossed([{ isIntersecting: true }]);
      released.splice(0).forEach((change) => change());
      await settleEditsQueue();
      counter.count('requests', requests.length - before);
    });
    assert.equal(measured.domMutations, 1, 'listed as it was reached, and not again at the release');
    return measured;
  };
  await measureScalePair({
    id: 'js:runtime/musicbrainz-corrections.js#listEditsQueueKindOnceReached',
    small: 1,
    large: 500,
    run: reached,
    budgets: { requests: 0, domMutations: 1, markupBytes: 1700 },
    growth: { metric: 'markupBytes', largeMinusSmallMax: 0 },
  });
});

test('a release found by sound names itself, links to it and says how many songs are on it', async () => {
  const group = '33333333-3333-4333-8333-333333333333';
  const row = { field: 'release', label: 'Release', disc_number: 0, track_number: 0, current_value: '', proposed_value: group,
    kind: 'sound_release', mode: 'review', state: 'pending', source: 'musicbrainz',
    sound: { title: 'Harbour Glass', agreeing: 4, songs: 5 } };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: {
    ...APPLIED, kinds: [...APPLIED.kinds, { kind: 'sound_release', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.applied, sound_release: { albums: [{ album_key: 'k9', album_title: 'Untitled',
      artist_name: 'Copper Tide', source: 'musicbrainz', track_count: 5, rows: [row] }], next_after: null } } } } });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.match(text(html), /Release found by sound 1 album, 1 change/);
  const shown = shownRow(html, 'Harbour Glass');
  assert.match(text(shown), /Harbour Glass Found by sound: 4 of 5 songs are on this release/);
  assert.match(shown, new RegExp(`https://musicbrainz.org/release-group/${group}`));
  assert.doesNotMatch(text(shown).replace(/^[^>]*>/, ''), new RegExp(group), 'the id is never shown');
});

test('a release being saved says so on its row alone, and saved it leaves the open queue alone: the counts are read, every loaded page and the selection stay', async () => {
  const row = { field: 'release', disc_number: 0, track_number: 0, current_value: '', kind: 'sound_release',
    proposed_value: '33333333-3333-4333-8333-333333333333', mode: 'review', state: 'approved' };
  const album = (key) => ({ album_key: key, album_title: key, artist_name: 'Copper Tide', track_count: 5, rows: [row] });
  const { context, requests, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'sound_release', albums: 2, rows: 2 }],
    pages: { ...FIRST_PAGES.review, sound_release: { albums: [album('k8'), album('k9')], next_after: null } } } } });
  await context.loadUtilityEditsQueue(true);
  const queue = (expression) => JSON.parse(vm.runInContext(`JSON.stringify(${expression})`, context));
  const others = () => queue("Object.values(editsQueue.pages).flatMap((page) => page.rows).filter((row) => row.kind !== 'sound_release')");
  const sounds = () => queue("editsQueue.pages['review:sound_release'].rows.map((row) => row.album_key)");
  const before = others();
  vm.runInContext('editsQueue.selected = new Set([editsQueue.pages["review:sound_release"].rows[0].id])', context);
  const read = requests.length;

  // Being saved: its row says so, nothing is read, and held again it is as before.
  const shown = () => shownRow(detail.innerHTML, 'k9');
  context.followEditsQueueSoundReleases(new Map([['k9', 'saving']]));
  assert.match(shown(), /aria-busy="true" data-cdt-busy-label="Saving"/);
  assert.doesNotMatch(shownRow(detail.innerHTML, 'k8'), /busy/);
  assert.doesNotMatch(text(shown().replace(/^[^>]*>/, '')), /Saving/, 'the word is drawn over the row, not written into it');
  context.followEditsQueueSoundReleases(new Map([['k9', 'held']]));
  assert.doesNotMatch(shown(), /busy/);
  assert.equal(requests.length, read);
  context.followEditsQueueSoundReleases(new Map([['k9', 'saving']]));

  await context.followEditsQueueSoundReleases(new Map([['k9', 'left']]));

  assert.deepEqual(sounds(), ['k8']);
  assert.deepEqual(others(), before);
  assert.equal(queue('[...editsQueue.selected]').length, 1);
  assert.equal(requests.length, read + 1);
  assert.match(requests.at(-1)[1], /collapsed=[^&]*sound_release/, 'the counts alone, no page');

  // The app stopped in the middle of a save and never said how it ended: when the connection is back the queue is
  // read again, and no row says "Saving" any longer. Until then its buttons are off for the keyboard too.
  context.followEditsQueueSoundReleases(new Map([['k8', 'saving']]));
  assert.match(shownRow(detail.innerHTML, 'k8'), /data-cdt-busy-label="Saving"/);
  assert.equal((shownRow(detail.innerHTML, 'k8').match(/<button[^>]* disabled/g) || []).length,
    (shownRow(detail.innerHTML, 'k8').match(/<button/g) || []).length, 'no button of it can be pressed');
  await context.refreshEditsQueueAfterChange();
  assert.doesNotMatch(shownRow(detail.innerHTML, 'k8'), /busy/);
  const again = requests.length;

  // Not shown: nothing is read until the queue is opened again.
  context.state.utility.activeTab = 'log-history';
  assert.equal(context.followEditsQueueSoundReleases(new Map([['k8', 'saving']])), null);
  await context.followEditsQueueSoundReleases(new Map([['k8', 'left']]));
  assert.equal(requests.length, again);
  assert.equal(queue('editsQueue.kinds'), null);
});

test('a loose track\'s tag found by sound says so beside its change, one found by its names does not', async () => {
  const row = { field: 'title', label: 'Title', disc_number: 0, track_number: 0, current_value: '', proposed_value: 'Harbour Glass',
    kind: 'loose_track', mode: 'review', state: 'pending', source: 'musicbrainz', track_title: 'Track 07', local_track_id: 7 };
  const { context } = queueContext({});
  const change = (extra) => text(context.editsQueueTableRow({ ...row, id: 'r1', ...extra }).cells.change);
  assert.match(change({ found_by: 'sound' }), /→ Harbour Glass Found by sound$/);
  assert.match(change({}), /→ Harbour Glass$/);
});

test('a loose track\'s tag that was not written says why beside its change, as a folder that stayed does', () => {
  const { context } = queueContext({});
  const row = { id: 'r1', field: 'title', label: 'Title', disc_number: 0, track_number: 0, current_value: 'Harbuor Glass',
    proposed_value: 'Harbour Glass', kind: 'loose_track', mode: 'review', state: 'approved', source: 'musicbrainz',
    track_title: 'Harbuor Glass', local_track_id: 7 };
  const change = (extra) => context.editsQueueTableRow({ ...row, ...extra }).cells.change;
  const alert = context.window.AlertComponent.buildSmallAlertHtml({ severity: 'warning', message: 'Its file is in use.' });
  const lines = (extra) => context.editsQueueTableRow({ ...row, ...extra }).className;
  assert.ok(!change({}).includes('edits-queue-change'));
  assert.ok(!lines({}).includes('edits-queue-row--reason'));
  assert.ok(change({ reason: 'Its file is in use.' }).includes(alert));
  // Its own line under the change, and a row that lies over the next one while the reason is open.
  assert.ok(change({ reason: 'Its file is in use.' }).startsWith('<span class="edits-queue-change edits-queue-change--reason">'));
  assert.ok(lines({ reason: 'Its file is in use.' }).includes('edits-queue-row--reason'));
});

test('a loose track\'s title is listed under Loose Tracks by its track, counted in tracks, with Applied and Undo', async () => {
  const row = { field: 'title', label: 'Title', disc_number: 0, track_number: 0, current_value: 'Harbuor Glass',
    proposed_value: 'Harbour Glass', kind: 'loose_track', mode: 'auto', state: 'applied', source: 'musicbrainz',
    track_title: 'Harbuor Glass', local_track_id: 7 };
  const { context, detail } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=applied': { status: 200, body: {
    ...APPLIED, kinds: [...APPLIED.kinds, { kind: 'loose_track', albums: 1, rows: 2 }],
    pages: { ...FIRST_PAGES.applied, loose_track: { albums: [{ album_key: 'loose-track:7', album_title: '',
      artist_name: 'Copper Tide', source: 'musicbrainz', track_count: 1,
      rows: [row, { ...row, field: 'year', current_value: '', proposed_value: '1998', label: 'Year' }] }],
      next_after: null } } } } });
  await context.loadUtilityEditsQueue(true);
  const html = detail.innerHTML;

  assert.match(text(html), /Loose Tracks 1 track, 2 changes/);
  assert.match(text(html), /Year none → 1998 Applied Undo/, 'each corrected tag is a row of its own');
  const shown = shownRow(html, 'Harbuor Glass');
  assert.match(shown, /data-cdt-column="artist"[^>]*>Copper Tide</);
  assert.match(shown, /data-cdt-column="album"[^>]*></, 'a file that names no album shows none');
  assert.match(shown, /data-cdt-column="track"[^>]*>Harbuor Glass</);
  assert.match(shown, /data-cdt-column="field"[^>]*>Title</);
  assert.match(text(shown), /Harbuor Glass → Harbour Glass/);
  assert.match(text(shown), /Applied Undo/);
});

test('the room a kind keeps while it loads is that of the pages the server brings, not of 50 albums', () => {
  const { context } = loadContext({ activeTab: 'edits-queue' });
  const room = (sections) => {
    context.counts = sections;
    return vm.runInContext(`(() => {
      [editsQueueRowStride, editsQueueTableRoom] = [40, 30];
      editsQueue.sections = { review: [], applied: [] };
      Object.entries(counts).forEach(([section, held]) => { editsQueue.sections[section] = [{ kind: 'case', ...held }]; });
      return editsQueueKindRoom({ kind: 'case', albums: 1, rows: 1, sections: Object.keys(counts) });
    })()`, context);
  };
  assert.equal(room({ applied: { albums: 2000, rows: 12000 } }), 9 * 6 * 40 + 30, 'the ninth album of six changes ends the page');
  assert.equal(room({ applied: { albums: 2000, rows: 2000 } }), 50 * 40 + 30, 'fifty albums of one change');
  assert.equal(room({ applied: { albums: 3, rows: 12 } }), 12 * 40 + 30, 'all there is');
  assert.equal(room({ review: { albums: 3, rows: 3 }, applied: { albums: 2000, rows: 12000 } }), (3 + 54) * 40 + 30, 'a page of each section');
  assert.equal(room({ applied: { albums: 0, rows: 0 } }), 0, 'nothing listed keeps no room');
  const python = read('music_app/services/musicbrainz_corrections.py').match(/^EDITS_QUEUE_PAGE_ROWS = (\d+)/m)[1];
  assert.equal(vm.runInContext('EDITS_QUEUE_PAGE_ROWS', context), Number(python), 'the server\'s own page');
});


const DISC_FOLDER_ROW = { field: 'folder', disc_number: 0, track_number: 0, current_value: 'Harbour Nights',
  proposed_value: '2002 - Glass Harbour/CD2', kind: 'album_folder', mode: 'review', state: 'pending', local_track_id: 21,
  move_from: 'Harbour Nights', move_home: 'X:/Music/Mira Vale' };

function discFolderQueue(row = DISC_FOLDER_ROW, allowed = [MOVE_ACTION]) {
  return queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: {
    ...REVIEW, kinds: [...REVIEW.kinds, { kind: 'album_folder', albums: 1, rows: 1 }],
    pages: { ...FIRST_PAGES.review, album_folder: { albums: [{ ...ALBUM, album_title: 'Glass Harbour', rows: [row] }],
      next_after: null } } } },
  'PUT /api/musicbrainz/corrections/move-target': { status: 200, body: { saved: true, folder_name: '.' } } }, { allowed });
}

test('a decision on a title or a year has the queue read again where a joined disc\'s folder of that album is listed', async () => {
  for (const [field, kind, read] of [['album', 'album_title', 1], ['year', 'original_year', 1], ['genre', 'genre', 0]]) {
    const decided = { ...DISC_FOLDER_ROW, field, kind, current_value: 'Old', proposed_value: 'New', local_track_id: null };
    const { context, requests } = queueContext({ 'GET /api/musicbrainz/corrections/edits?section=review': { status: 200, body: { ...REVIEW,
      kinds: [{ kind, albums: 1, rows: 1 }, { kind: 'album_folder', albums: 1, rows: 1 }],
      pages: { [kind]: { albums: [{ ...ALBUM, rows: [decided] }], next_after: null },
        album_folder: { albums: [{ ...ALBUM, rows: [DISC_FOLDER_ROW] }], next_after: null } } } },
    'POST /api/musicbrainz/corrections/rows/approve': { status: 200, body: { decided: 1 } } }, { allowed: [MOVE_ACTION] });
    await context.loadUtilityEditsQueue(true);
    const reads = () => requests.filter(([, url]) => url === QUEUE_URL).length;
    const before = reads();
    const row = vm.runInContext('editsQueueListedRows()', context).find((listed) => listed.field === field);

    await context.decideEditsQueueRows('approve', [row]);

    assert.equal(reads() - before, read, `${field}: the folder's row ${read ? 'may have another name' : 'keeps its name'}`);
  }
});

test('a joined disc\'s folder row names the folder to hold the album folder, its album folder and disc dim after it', async () => {
  const { context, detail, requests } = discFolderQueue();
  await context.loadUtilityEditsQueue(true);
  const line = () => shownRow(detail.innerHTML, 'Move to');

  assert.match(text(detail.innerHTML), /Album in multiple folders 1 album, 1 change/);
  assert.match(text(detail.innerHTML), /Harbour Nights/);
  assert.match(line(), /<input[^>]*value="X:\/Music\/Mira Vale"[^>]*placeholder="Folder for the album"/);
  assert.match(line(), /data-path-input-suffix>\/2002 - Glass Harbour\/CD2</, 'what the app adds, not the user\'s to change');
  assert.doesNotMatch(line(), /data-path-input-suffix-editable/);
  assert.doesNotMatch(approveButton(shownRow(detail.innerHTML, 'Harbour Nights')), /\sdisabled/);

  // Another folder for the album folder is saved by the disc's track; an emptied box is the proposed one again.
  const rowId = context.editsQueueShownListedRows().find((entry) => entry.field === 'folder').id;
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, 'Y:/Shelf/Mira Vale'));
  assert.match(line(), /value="Y:\/Shelf\/Mira Vale"/);
  await context.handleEditsQueueMoveChange(moveLineEvent(rowId, ''));
  assert.match(line(), /value="X:\/Music\/Mira Vale"/);
  assert.deepEqual(requests.filter(([method]) => method === 'PUT').map(([, , body]) => [body.local_track_id, body.parent_path]),
    [[21, 'Y:/Shelf/Mira Vale'], [21, '']]);
});

test('a joined disc\'s folder row with no folder to propose asks for one before it can be approved', async () => {
  const { context } = discFolderQueue({ ...DISC_FOLDER_ROW, move_home: null });
  await context.loadUtilityEditsQueue(true);
  const row = context.editsQueueShownListedRows().find((entry) => entry.field === 'folder');
  assert.equal(vm.runInContext('editsQueueApprovable', context)(row), false);
  assert.equal(vm.runInContext('editsQueueApprovable', context)({ ...row, move_parent: 'Y:/Shelf/Mira Vale' }), true);
});

test('where moving files is not allowed (a phone), a row that moves files is read but has no Approve and no "Move to"', async () => {
  const outside = { ...DISC_FOLDER_ROW, current_value: 'Ember extra', proposed_value: 'Ember', move_from: 'Ember extra',
    move_home: 'X:/Music/Ember' };
  for (const row of [DISC_FOLDER_ROW, outside]) {
    const { context, detail } = discFolderQueue(row, []);
    await context.loadUtilityEditsQueue(true);

    assert.match(text(detail.innerHTML), /Album in multiple folders 1 album, 1 change/);
    assert.match(text(detail.innerHTML), new RegExp(row.current_value));
    assert.doesNotMatch(detail.innerHTML, /Move to|compact-data-table-row--attached/);
    // The queue's other rows keep their Approve: only the row that moves files has none.
    const shown = shownRow(detail.innerHTML, row.current_value);
    assert.match(shown, /data-cdt-column="field"[^>]*>Folder</);
    assert.doesNotMatch(shown, /data-edits-queue-row-action="approve"/);
    assert.match(detail.innerHTML, /data-edits-queue-row-action="approve"/, 'a row that moves no file is still approved here');
    const listed = context.editsQueueShownListedRows().find((entry) => entry.field === 'folder');
    assert.equal(vm.runInContext('editsQueueApprovable', context)(listed), false, 'nor with the rows picked above the list');
  }
});
