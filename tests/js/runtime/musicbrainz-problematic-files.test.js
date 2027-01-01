const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

const GERMAN = 'ec7bd678-53d1-4ad4-8e59-639ce44f583f';
const TRANCE = '6ca41771-44c2-4340-ad5c-9f732ac98187';

function loadContext({ item, responses = {} } = {}) {
  const requests = [];
  const renders = [];
  const context = {
    console, URL,
    ButtonComponent,
    state: { utility: { problematicFiles: item ? [item] : [], selectedProblematicKey: item?.key || '' } },
    document: { querySelector: () => null },
    window: { open: (...args) => requests.push(['open', ...args]) },
    setTimeout: (callback) => { callback(); return 1; },
    clearTimeout: () => {},
    buildAlbumArtboxHtml: ({ label }) => `<span class="artbox" aria-label="${label}"></span>`,
    renderProblematicFiles: () => renders.push('render'),
    loadProblematicFiles: async () => renders.push('reload'),
    refreshGalleryArtistMusicBrainzStatus: () => {},
    fetch: async (url, options = {}) => {
      requests.push([options.method || 'GET', url, options.body ? JSON.parse(options.body) : undefined]);
      const response = responses[`${options.method || 'GET'} ${url}`] || { status: 200, body: {} };
      return { ok: response.status < 400, status: response.status, json: async () => response.body };
    },
  };
  vm.createContext(context);
  for (const file of [
    'music_app/static/js/runtime/markup-format-helpers.js',
    'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/compact-data-table.js',
    'music_app/static/js/runtime/album-details-components.js',
    'music_app/static/js/runtime/album-research.js',
    'music_app/static/js/runtime/album-page-link.js',
    'music_app/static/js/runtime/musicbrainz-album-info.js',
    'music_app/static/js/runtime/utility-list-builders.js',
    'music_app/static/js/runtime/problematic-detail-builders.js',
    'music_app/static/js/runtime/unmatched-album-detail.js',
    'music_app/static/js/runtime/player-and-waveform.js',
  ]) {
    vm.runInContext(read(file), context, { filename: file });
  }
  return { context, requests, renders };
}

function artistItem(overrides = {}) {
  return {
    key: 'musicbrainz-artist:7', entity_kind: 'artist', local_artist_id: 7,
    musicbrainz_occurrence_id: '19', name: 'Axxis', album_artist: 'Axxis',
    problem_reasons: ['MBID: Multiple matches'], local_album_count: 12, ...overrides,
  };
}

function detail(overrides = {}) {
  return {
    local_artist_id: 7, local_artist_name: 'Axxis', match_state: 'ambiguous',
    problem_reason_code: 'musicbrainz_artist_ambiguous', unresolved_reason: 'MBID: Multiple matches',
    local_album_count: 12, last_checked_at: '2026-11-04T12:00:00Z',
    candidates: [
      { artist_mbid: GERMAN, canonical_name: 'Axxis', country: 'Germany', artist_kind: 'Group',
        evidence_summary: '11 of 12 albums agree', musicbrainz_url: `https://musicbrainz.org/artist/${GERMAN}` },
      { artist_mbid: TRANCE, canonical_name: 'Axxis', artist_kind: 'Group', disambiguation: 'trance duo',
        evidence_summary: 'Name only', musicbrainz_url: `https://musicbrainz.org/artist/${TRANCE}` },
    ],
    ...overrides,
  };
}

test('artist rows reuse the NavigationTree item with the approved Artist subtitle', () => {
  const { context } = loadContext();
  const options = context.getProblematicAlbumNavigationOptions(artistItem(), false);
  assert.equal(options.label, 'Axxis');
  assert.equal(options.subtitle, 'Artist · MBID: Multiple matches');
  assert.equal(options.attributes['data-problematic-album-key'], 'musicbrainz-artist:7');
  assert.match(options.artworkHtml, /aria-label="Artist Axxis"/);
});

test('multiple matches render a three-column single-selection table with footer assignment', async () => {
  const item = artistItem();
  const { context } = loadContext({ item, responses: { 'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: detail() } } } });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });

  const html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html, /data-cdt-selection="single"/);
  assert.match(html, /Candidate artist \/ MBID/);
  assert.match(html, /Local evidence/);
  assert.equal((html.match(/data-musicbrainz-select-identity=/g) || []).length, 2);
  assert.match(html, /11 of 12 albums agree/);
  assert.match(html, new RegExp(`ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz.org/artist/${GERMAN}"`));
  assert.match(html, /Germany · Group/);
  const assign = html.match(/<button[^>]*data-musicbrainz-assign="1"[^>]*>/)[0];
  assert.match(assign, /ui-button--primary/);
  assert.match(assign, /disabled/, 'nothing is assigned until the owner picks a candidate');
  assert.doesNotMatch(html, /Keep unresolved|Keep current MBID/);
});

test('selecting a candidate and assigning sends the exact MBID, then reloads', async () => {
  const item = artistItem();
  const { context, requests, renders } = loadContext({
    item,
    responses: {
      'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: detail() } },
      'PUT /api/musicbrainz/artists/7/match': { status: 200, body: { assigned: true } },
    },
  });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });

  context.handleMusicBrainzArtistProblemEvent({ type: 'change', target: {
    value: GERMAN, matches: (selector) => selector === '[data-musicbrainz-select-identity]', closest: () => null,
  } });
  assert.doesNotMatch(context.buildMusicBrainzArtistProblemDetail(item).match(/<button[^>]*data-musicbrainz-assign="1"[^>]*>/)[0], /disabled/);

  const assignTarget = { matches: () => false, closest: (selector) => (selector === '[data-musicbrainz-assign]' ? {} : null) };
  assert.equal(context.handleMusicBrainzArtistProblemEvent({ type: 'click', target: assignTarget, preventDefault() {} }), true);
  await new Promise((resolve) => setImmediate(resolve));

  const put = requests.find(([method]) => method === 'PUT');
  assert.deepEqual(put.slice(0, 2), ['PUT', '/api/musicbrainz/artists/7/match']);
  assert.equal(put[2].artist_mbid, GERMAN);
  assert.ok(renders.includes('reload'));
});

test('metadata conflict compares current and suggested identities with keep and assign actions', async () => {
  const item = artistItem({ problem_reasons: ['MBID: Metadata conflict'] });
  const conflict = detail({
    problem_reason_code: 'musicbrainz_artist_metadata_conflict', unresolved_reason: 'MBID: Metadata conflict',
    artist_mbid: TRANCE, canonical_name: 'ARIA', country: 'Chile', musicbrainz_url: `https://musicbrainz.org/artist/${TRANCE}`,
    candidates: [{ artist_mbid: GERMAN, canonical_name: 'Ария', country: 'Russia', evidence_summary: '37 of 38 albums agree',
      musicbrainz_url: `https://musicbrainz.org/artist/${GERMAN}` }],
  });
  const { context } = loadContext({ item, responses: { 'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: conflict } } } });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });

  const html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html, /Artist identity \/ MBID/);
  assert.match(html, /Currently assigned: ARIA/);
  assert.match(html, /Suggested: Ария/);
  const keep = html.match(/<button[^>]*data-musicbrainz-keep-current="1"[^>]*>/)[0];
  assert.match(keep, /ui-button--secondary/);
  assert.doesNotMatch(html.match(/<button[^>]*data-musicbrainz-assign="1"[^>]*>/)[0], /disabled/,
    'the suggested identity starts selected');
});

test('an unconfirmed single name match is offered as a candidate to confirm, not as a conflict', async () => {
  const item = artistItem({ problem_reasons: ['MBID: Unconfirmed match'] });
  const unconfirmed = detail({
    problem_reason_code: 'musicbrainz_manual_review_required', unresolved_reason: 'MBID: Unconfirmed match',
    candidates: [{ artist_mbid: GERMAN, canonical_name: 'Axxis', evidence_summary: '0 of 2 albums agree',
      musicbrainz_url: `https://musicbrainz.org/artist/${GERMAN}` }],
  });
  const { context, requests } = loadContext({ item, responses: { 'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: unconfirmed } } } });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });

  const html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html, /Candidate artists/);
  assert.match(html, /0 of 2 albums agree/);
  assert.doesNotMatch(html, /Identity comparison|Keep current MBID/);
  assert.ok(!requests.some(([method]) => method === 'PUT'), 'nothing is assigned until the owner clicks Assign MBID');
});

test('a match its albums credits made stays to confirm, with the current artist and Keep', async () => {
  const item = artistItem({ problem_reasons: ['MBID: Unconfirmed match'] });
  const promoted = detail({
    problem_reason_code: 'musicbrainz_manual_review_required', unresolved_reason: 'MBID: Unconfirmed match',
    match_state: 'matched', artist_mbid: TRANCE, canonical_name: 'ARIA', musicbrainz_url: `https://musicbrainz.org/artist/${TRANCE}`,
    evidence_summary: 'Every album matched to a MusicBrainz release credits this artist.',
    candidates: [{ artist_mbid: GERMAN, canonical_name: 'Ария', evidence_summary: '0 of 2 albums agree',
      musicbrainz_url: `https://musicbrainz.org/artist/${GERMAN}` }],
  });
  const { context } = loadContext({ item, responses: { 'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: promoted } } } });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });

  const html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html, /Candidate artists/);
  assert.match(html, /Currently assigned: ARIA/);
  assert.match(html, /Suggested: Ария/);
  assert.match(html, /<button[^>]*data-musicbrainz-keep-current="1"[^>]*>/);
});

test('not found offers manual search, a gated artist-page link and verified assignment only', async () => {
  const item = artistItem({ problem_reasons: ['MBID: Not found'] });
  const notFound = detail({ problem_reason_code: 'musicbrainz_artist_not_found', unresolved_reason: 'MBID: Not found', candidates: [] });
  const { context, requests } = loadContext({
    item,
    responses: {
      'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: notFound } },
      'POST /api/musicbrainz/artists/7/validate': { status: 200, body: { candidate: { artist_mbid: GERMAN, canonical_name: 'Axxis' } } },
    },
  });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });

  let html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html, /No MusicBrainz artist matched automatically\./);
  assert.match(html, /MusicBrainz artist URL or MBID/);
  assert.match(html, /data-open-musicbrainz-url="https:\/\/musicbrainz\.org\/search\?query=Axxis&amp;type=artist&amp;method=indexed"/);
  assert.match(html.match(/<button[^>]*aria-label="Open entered artist on MusicBrainz"[^>]*>/)[0], /disabled/);
  assert.match(html.match(/<button[^>]*data-musicbrainz-assign="1"[^>]*>/)[0], /disabled/);

  assert.equal(context.readMusicBrainzArtistMbid(`https://musicbrainz.org/artist/${GERMAN}`), GERMAN);
  assert.equal(context.readMusicBrainzArtistMbid('https://musicbrainz.org/release/' + GERMAN), null);
  context.handleMusicBrainzArtistProblemEvent({ type: 'input', target: {
    value: `https://musicbrainz.org/artist/${GERMAN}`,
    matches: (selector) => selector === '[data-musicbrainz-manual-artist]', closest: () => null,
  } });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requests.find(([method]) => method === 'POST').slice(1), [
    '/api/musicbrainz/artists/7/validate', { artist_reference: `https://musicbrainz.org/artist/${GERMAN}` },
  ]);
  html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.doesNotMatch(html.match(/<button[^>]*data-musicbrainz-assign="1"[^>]*>/)[0], /disabled/);
  assert.doesNotMatch(html.match(/<button[^>]*aria-label="Open entered artist on MusicBrainz"[^>]*>/)[0], /disabled/);
});

test('provider unavailable shows retry status and Retry now without candidate selection', async () => {
  const item = artistItem({ problem_reasons: ['MusicBrainz: Provider unavailable'] });
  const provider = detail({
    problem_reason_code: 'musicbrainz_provider_retry_exhausted', unresolved_reason: 'MusicBrainz: Provider unavailable',
    last_attempt_at: '2026-11-04T12:00:00Z', next_attempt_at: null,
  });
  const { context, requests } = loadContext({
    item,
    responses: {
      'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: provider } },
      'POST /api/musicbrainz/artists/7/retry': { status: 202, body: { enqueued: true } },
    },
  });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });

  const html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html, /Retry status/);
  assert.match(html, /Last attempt/);
  assert.match(html, /With the next library scan/);
  assert.match(html, /Restore the configured local service/);
  assert.doesNotMatch(html, /data-cdt-selection|data-musicbrainz-assign/);
  context.handleMusicBrainzArtistProblemEvent({ type: 'click', preventDefault() {}, target: {
    matches: () => false, closest: (selector) => (selector === '[data-musicbrainz-retry]' ? {} : null),
  } });
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(requests.some(([method, url]) => method === 'POST' && url === '/api/musicbrainz/artists/7/retry'));
});

test('a queued retry polls only its artist detail then reloads Problematic Files once', async () => {
  const item = artistItem();
  item.musicbrainz_detail = detail({
    problem_reason_code: 'musicbrainz_provider_retry_exhausted',
    unresolved_reason: 'MusicBrainz: Provider unavailable',
    last_attempt_at: '2026-11-04T12:00:00Z',
  });
  const { context, requests } = loadContext({ item });
  let summaryLoads = 0;
  let statusLoads = 0;
  context.waitForBrowserTimeout = async () => {};
  context.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    requests.push([method, url, options.body ? JSON.parse(options.body) : undefined]);
    if (method === 'POST') {
      return { ok: true, status: 202, json: async () => ({ enqueued: true }) };
    }
    statusLoads += 1;
    return statusLoads < 3
      ? { ok: true, status: 200, json: async () => ({ artist: { problem_occurrence_id: 19 } }) }
      : { ok: false, status: 404, json: async () => ({ detail: 'Artist was not found.' }) };
  };
  context.loadProblematicFiles = async () => {
    summaryLoads += 1;
    context.state.utility.problematicFiles = [];
    return context.state.utility.problematicFiles;
  };

  await context.runMusicBrainzArtistMutation(
    item,
    () => context.postMusicBrainzArtistAction(item, 'retry', {}),
    'MusicBrainz retry queued.',
    { refreshSurvivingDetail: true },
  );

  assert.deepEqual(requests.map(([method, url]) => [method, url]), [
    ['POST', '/api/musicbrainz/artists/7/retry'],
    ['GET', '/api/musicbrainz/artists/7'],
    ['GET', '/api/musicbrainz/artists/7'],
    ['GET', '/api/musicbrainz/artists/7'],
  ]);
  assert.equal(summaryLoads, 1);
  assert.deepEqual(context.state.utility.problematicFiles, []);
});

test('a queued retry refreshes the rendered status after a new failed attempt', async () => {
  const item = artistItem();
  item.musicbrainz_detail = detail({
    problem_reason_code: 'musicbrainz_provider_retry_exhausted',
    unresolved_reason: 'MusicBrainz: Provider unavailable',
    last_attempt_at: '2026-11-04T12:00:00Z',
  });
  const { context, requests } = loadContext({ item });
  const previousRenderedStatus = context.buildMusicBrainzArtistProblemDetail(item)
    .match(/<dt>Last attempt<\/dt><dd>([^<]+)<\/dd>/)[1];
  let statusLoads = 0;
  let summaryLoads = 0;
  context.waitForBrowserTimeout = async () => {};
  context.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    requests.push([method, url]);
    if (method === 'POST') return { ok: true, status: 202, json: async () => ({ enqueued: true }) };
    statusLoads += 1;
    if (statusLoads === 3) {
      return { ok: true, status: 200, json: async () => ({ artist: detail({
        problem_reason_code: 'musicbrainz_provider_retry_exhausted',
        unresolved_reason: 'MusicBrainz: Provider unavailable',
        last_attempt_at: '2026-11-04T12:01:00Z',
      }) }) };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({ artist: {
        problem_occurrence_id: 19,
        last_attempt_at: statusLoads === 1 ? null : '2026-11-04T12:01:00Z',
      } }),
    };
  };
  context.loadProblematicFiles = async () => { summaryLoads += 1; return [item]; };

  await context.runMusicBrainzArtistMutation(
    item,
    () => context.postMusicBrainzArtistAction(item, 'retry', {}),
    'MusicBrainz retry queued.',
    { refreshSurvivingDetail: true },
  );

  assert.deepEqual(requests, [
    ['POST', '/api/musicbrainz/artists/7/retry'],
    ['GET', '/api/musicbrainz/artists/7'],
    ['GET', '/api/musicbrainz/artists/7'],
    ['GET', '/api/musicbrainz/artists/7'],
  ]);
  assert.equal(summaryLoads, 1);
  assert.equal(item.musicbrainz_detail.last_attempt_at, '2026-11-04T12:01:00Z');
  const refreshedRenderedStatus = context.buildMusicBrainzArtistProblemDetail(item)
    .match(/<dt>Last attempt<\/dt><dd>([^<]+)<\/dd>/)[1];
  assert.notEqual(refreshedRenderedStatus, previousRenderedStatus);
});

test('persisted read-only artist detail disables unavailable mutations', () => {
  const item = artistItem();
  const { context } = loadContext({ item });
  item.musicbrainz_ui = { selectedMbid: GERMAN, validated: { artist_mbid: GERMAN } };

  item.musicbrainz_detail = detail({ actions_available: false });
  let html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html.match(/<button[^>]*data-musicbrainz-assign="1"[^>]*>/)[0], /disabled/);

  item.musicbrainz_detail = detail({
    actions_available: false,
    problem_reason_code: 'musicbrainz_artist_metadata_conflict',
    unresolved_reason: 'MBID: Metadata conflict',
    artist_mbid: TRANCE,
  });
  html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html.match(/<button[^>]*data-musicbrainz-keep-current="1"[^>]*>/)[0], /disabled/);

  item.musicbrainz_detail = detail({
    actions_available: false,
    problem_reason_code: 'musicbrainz_artist_not_found',
    unresolved_reason: 'MBID: Not found',
    candidates: [],
  });
  html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html.match(/<input[^>]*data-musicbrainz-manual-artist="1"[^>]*>/)[0], /disabled/);

  item.musicbrainz_detail = detail({
    actions_available: false,
    problem_reason_code: 'musicbrainz_provider_retry_exhausted',
    unresolved_reason: 'MusicBrainz: Provider unavailable',
  });
  html = context.buildMusicBrainzArtistProblemDetail(item);
  assert.match(html.match(/<button[^>]*data-musicbrainz-retry="1"[^>]*>/)[0], /disabled/);
});

test('external links open only exact MusicBrainz pages', () => {
  const { context, requests } = loadContext({ item: artistItem() });
  const click = (url) => context.handleMusicBrainzArtistProblemEvent({ type: 'click', preventDefault() {}, target: {
    closest: (selector) => (selector === '[data-open-musicbrainz-url]' ? { dataset: { openMusicbrainzUrl: url } } : null),
  } });
  click(`https://musicbrainz.org/artist/${GERMAN}`);
  click('https://example.test/phish');
  assert.deepEqual(requests.filter(([kind]) => kind === 'open').map(([, url]) => url), [`https://musicbrainz.org/artist/${GERMAN}`]);
});

function loadGalleryStatus({ owner = true, artists = [] } = {}) {
  const requests = [];
  let renders = 0;
  const context = {
    console, URL,
    ButtonComponent: require('../../../music_app/static/js/button-component.js'),
    state: { status: { allowed_actions: owner ? { 'catalogue.enrichment.request': true } : {} } },
    virtualGrid: { render: () => { renders += 1; } },
    fetch: async (url) => { requests.push(url); return { ok: true, json: async () => ({ artists }) }; },
  };
  vm.createContext(context);
  vm.runInContext(read('music_app/static/js/runtime/gallery-main-components.js'), context);
  return { context, requests, getRenders: () => renders };
}

test('owner gallery status maps active problems and pending first lookups by local artist', async () => {
  const { context, requests, getRenders } = loadGalleryStatus({ artists: [
    { local_artist_name: 'Axxis', unresolved_reason: 'MBID: Multiple matches', problem_occurrence_id: 19, match_state: 'ambiguous' },
    { local_artist_name: 'Angra', unresolved_reason: null, problem_occurrence_id: null, match_state: 'pending' },
    { local_artist_name: 'Nightwish', unresolved_reason: null, problem_occurrence_id: null, match_state: 'matched' },
  ] });

  assert.equal(await context.refreshGalleryArtistMusicBrainzStatus(), true);
  assert.deepEqual(requests, ['/api/musicbrainz/artists/status']);
  assert.equal(getRenders(), 1);
  assert.deepEqual(JSON.parse(JSON.stringify(context.getGalleryArtistMusicBrainzStatus({ artist: 'axxis' }))),
    { problem: { occurrence_id: '19', label: 'MBID: Multiple matches' }, state: '' });
  assert.equal(context.getGalleryArtistMusicBrainzStatus({ artist: 'Angra' }).state, 'pending');
  assert.equal(context.getGalleryArtistMusicBrainzStatus({ artist: 'Nightwish' }).problem, null);
  assert.equal(await context.refreshGalleryArtistMusicBrainzStatus(), false, 'refresh is throttled');
});

test('non-owners never request repair status', async () => {
  const { context, requests } = loadGalleryStatus({ owner: false });
  assert.equal(await context.refreshGalleryArtistMusicBrainzStatus({ force: true }), false);
  assert.deepEqual(requests, []);
});

test('alias-combined gallery groups receive status by canonical identity, problems winning', async () => {
  const { context } = loadGalleryStatus({ artists: [
    { local_artist_name: 'Kipelov', gallery_artist: 'Кипелов', unresolved_reason: null,
      problem_occurrence_id: null, match_state: 'pending' },
    { local_artist_name: 'Kipelov Band', gallery_artist: 'Кипелов', unresolved_reason: 'MBID: Not found',
      problem_occurrence_id: 31, match_state: 'not_found' },
  ] });

  await context.refreshGalleryArtistMusicBrainzStatus();

  const status = context.getGalleryArtistMusicBrainzStatus({ artist: 'Кипелов' });
  assert.equal(status.problem.occurrence_id, '31');
  assert.equal(context.getGalleryArtistMusicBrainzStatus({ artist: 'Kipelov' }).problem, null,
    'the local alias name is not a Gallery group');
});

test('server-shaped owner status payloads put the warning on the Gallery artist separator', async () => {
  // Same shapes the server returns: /status allowed_actions (as_payload) and /api/musicbrainz/artists/status.
  const shellStatus = { allowed_actions: { 'library.loops.create': true, 'catalogue.enrichment.request': true } };
  const { context } = loadGalleryStatus({ artists: [
    { local_artist_id: 158170, local_artist_name: '3 Crows', gallery_artist: '3 Crows', match_state: null,
      problem_occurrence_id: 424, unresolved_reason: 'MBID: Not found' },
  ] });
  context.state.status = shellStatus;
  context.escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  vm.runInContext(read('music_app/static/js/runtime/alert-components.js'), context);

  assert.equal(await context.refreshGalleryArtistMusicBrainzStatus({ force: true }), true);
  const group = { artist: '3 Crows', albums: [{}] };
  const status = context.getGalleryArtistMusicBrainzStatus(group);
  const separator = context.buildFamilyArtistHeaderHtml({
    artist: '3 Crows', albumCount: 1, artistMusicBrainzProblem: status.problem, artistMusicBrainzState: status.state,
  });

  assert.match(separator, /data-open-musicbrainz-artist-problem="424"/);
  assert.match(separator, /MBID: Not found/);
  assert.match(separator, /aria-label="Open MBID: Not found for 3 Crows"/);
});

test('without the server enrichment action the Gallery shows no artist warnings', async () => {
  const { context, requests } = loadGalleryStatus({ owner: false });
  context.state.status = { allowed_actions: { 'library.loops.create': true } };
  assert.equal(await context.refreshGalleryArtistMusicBrainzStatus({ force: true }), false);
  assert.deepEqual(requests, []);
});

test('the complete Problematic Files list accepts the server-shaped artist row', () => {
  // The exact row the server projects (tests/py/test_musicbrainz_problematic_files_projection.py).
  // Before it carried detail_loaded: false, the owner's complete list failed validation:
  // only the first page stayed, with a false "Unable to load" toast and no MBID filters.
  const row = JSON.parse(read('tests/fixtures/musicbrainz/problematic-artist-summary-item.json'));
  const context = { console };
  vm.createContext(context);
  vm.runInContext(read('music_app/static/js/runtime/utility-loaders-and-cover-lookup.js'), context, {
    filename: 'utility-loaders-and-cover-lookup.js',
  });
  const album = { key: 'axxis::kingdom of the night', name: 'Kingdom of the Night', problem_reasons: ['Missing year'], detail_loaded: false };

  const { summaryItems } = context.validateProblematicSummaryPayload({ ok: true, items: [row, album] });

  assert.deepEqual(summaryItems.map((item) => item.key), [row.key, album.key]);
});

test('an artist row never requests an album detail', async () => {
  const row = JSON.parse(read('tests/fixtures/musicbrainz/problematic-artist-summary-item.json'));
  const { context, requests } = loadContext({ item: row });
  vm.runInContext(read('music_app/static/js/runtime/utility-loaders-and-cover-lookup.js'), context, {
    filename: 'utility-loaders-and-cover-lookup.js',
  });

  assert.equal(await context.loadProblematicAlbumDetail(row.key, true), row);
  assert.deepEqual(requests, []);
});

test('the artist whose gallery is open is asked about every few seconds while its lookup runs, others every 30', async () => {
  const { context, requests } = loadGalleryStatus({ artists: [
    { local_artist_name: 'Selected Voice', match_state: 'pending' }, { local_artist_name: 'Other Voice', match_state: 'pending' },
  ] });
  let now = 1_000_000;
  context.Date = { now: () => now };
  const asksAfter = async (artist, elapsed) => {
    context.state.view = { selected_artist: artist };
    await context.refreshGalleryArtistMusicBrainzStatus({ force: true });
    now += elapsed;
    const before = requests.length;
    await context.refreshGalleryArtistMusicBrainzStatus();
    return requests.length > before;
  };

  assert.equal(await asksAfter('Selected Voice', 4999), false);
  assert.equal(await asksAfter('Selected Voice', 5000), true);
  assert.equal(await asksAfter('Settled Voice', 29999), false);
  assert.equal(await asksAfter('', 29999), false);
  assert.equal(await asksAfter('Settled Voice', 30000), true);
});

test('a changed artist status reloads the Gallery view so its links and pills update', async () => {
  let artists = [{ local_artist_name: 'Aina', unresolved_reason: null, problem_occurrence_id: null, match_state: 'pending' },
    { local_artist_name: 'Angra', unresolved_reason: null, problem_occurrence_id: null, match_state: 'pending' }];
  const shown = ['Aina'];
  const reloads = [];
  const context = {
    console, URL,
    state: { status: { allowed_actions: { 'catalogue.enrichment.request': true } } },
    virtualGrid: { render: () => {} },
    refreshCurrentViewAfterBackgroundCompletion: async () => { reloads.push('view'); return true; },
    getGalleryMainGroups: () => shown.map((artist) => ({ artist })),
    fetch: async () => ({ ok: true, json: async () => ({ artists }) }),
  };
  vm.createContext(context);
  vm.runInContext(read('music_app/static/js/runtime/gallery-main-components.js'), context);

  await context.refreshGalleryArtistMusicBrainzStatus();
  assert.deepEqual(reloads, [], 'the first status load keeps the view it was loaded with');
  artists = artists.filter((row) => row.local_artist_name !== 'Aina');
  await context.refreshGalleryArtistMusicBrainzStatus({ force: true });
  assert.deepEqual(reloads, ['view'], 'a finished lookup of a shown artist reloads the shared Gallery projection');
  await context.refreshGalleryArtistMusicBrainzStatus({ force: true });
  assert.deepEqual(reloads, ['view'], 'an unchanged status does not reload again');
  artists = [];
  await context.refreshGalleryArtistMusicBrainzStatus({ force: true });
  assert.deepEqual(reloads, ['view'], 'a change for an artist the view does not show never reloads it');
});

test('Gallery country pills show the full country name, not the ISO code', () => {
  const context = { console };
  vm.createContext(context);
  vm.runInContext(read('music_app/static/js/runtime/markup-format-helpers.js'), context);
  vm.runInContext(read('music_app/static/js/runtime/gallery-main-components.js'), context);

  // The country sits on the header's first line, beside the artist name (owner 2026-12-01).
  const html = context.buildGalleryArtistMetadataHtml({ country: 'AT', genres: ['black metal'] });
  assert.match(html, /ui-metadata-pill--country">Austria</);
  assert.match(context.buildGalleryArtistMetadataHtml({ country: 'GB', genres: [] }), />United Kingdom</);
  assert.match(context.buildGalleryArtistMetadataHtml({ country: 'Russia', genres: [] }), />Russia</, 'stored names pass through');
});

test('the Artist info panel shows the artist pills main shows: its country, then up to three genres', () => {
  // FTC-MBID-003 (MBD1-13): the header split moved genres out of the country pill builder, and the panel,
  // still built from it alone, lost every genre pill. The "Genre unavailable" placeholder is never a pill.
  const context = { console };
  vm.createContext(context);
  vm.runInContext(read('music_app/static/js/runtime/markup-format-helpers.js'), context);
  vm.runInContext(read('music_app/static/js/runtime/gallery-main-components.js'), context);
  const panel = context.buildGalleryArtistInfoMetadataHtml;
  const country = (name) => `<span class="ui-metadata-pill ui-metadata-pill--country">${name}</span>`;
  const genre = (name) => `<span class="ui-metadata-pill ui-metadata-pill--gold ui-metadata-pill--genre">${name}</span>`;

  assert.equal(typeof panel, 'function', 'the panel has its own pill builder');
  assert.equal(panel({ country: 'FI', genres: ['Genre unavailable'] }), country('Finland'), 'no pill for no genre');
  assert.doesNotMatch(panel({ country: 'FI', genres: ['Genre unavailable', 'rock'] }), /unavailable/i);
  assert.equal(panel({ country: 'AT', genres: ['black metal', ' doom metal ', '', 'folk metal', 'pagan metal'] }),
    `${country('Austria')}${genre('black metal')}${genre('doom metal')}${genre('folk metal')}`,
    'real genres, trimmed, at most three, as main shows them');
  assert.equal(panel({ genres: ['<b>noise</b>'] }), genre('&lt;b&gt;noise&lt;/b&gt;'), 'escaped');
  assert.equal(panel(null), '');
  assert.doesNotMatch(panel({ country: 'FI', genres: ['rock'] }), /gallery-bar__/, 'no gallery bar markup in the panel');

  const interactions = read('music_app/static/js/runtime/gallery-main-interactions.js');
  const builder = interactions.slice(interactions.indexOf('function renderGalleryArtistInfo('));
  assert.match(builder, /const metadata = buildGalleryArtistInfoMetadataHtml\(group\.artist_musicbrainz\);/,
    'the panel is built from its own pills, genres included');
});

test('a MusicBrainz status change reloads only the Gallery view, never Problematic Files', () => {
  const source = read('music_app/static/js/runtime/gallery-refresh-and-status.js');
  const body = (name) => {
    const start = source.indexOf(`function ${name}(`);
    assert.notEqual(start, -1, name);
    const rest = source.slice(start);
    return rest.slice(0, rest.search(/\r?\n}\r?\n/));
  };
  // A2 calls refreshCurrentViewAfterBackgroundCompletion, which fetches the view only.
  assert.doesNotMatch(body('refreshCurrentViewAfterBackgroundCompletion'), /loadProblematicFiles|\/utilities\/problematic-files/);
  assert.doesNotMatch(body('fetchAndRender'), /loadProblematicFiles|\/utilities\/problematic-files/);
});

test('an artist MusicBrainz lacks shows its one problem label', async () => {
  const notFound = detail({ match_state: 'not_found', problem_reason_code: 'musicbrainz_artist_not_found', unresolved_reason: 'MBID: Not found', candidates: [] });
  const item = artistItem({ problem_reasons: ['MBID: Not found'] });
  const { context } = loadContext({ item, responses: { 'GET /api/musicbrainz/artists/7': { status: 200, body: { artist: notFound } } } });
  await context.loadMusicBrainzArtistProblemDetail(item, { render: false });
  const row = context.buildMusicBrainzArtistProblemDetail(item).match(/<div class="utility-album-problem-labels">.*?<\/div>/s)[0];
  assert.match(row, /alert-label--warning"[^>]*>MBID: Not found</);
  assert.equal((row.match(/alert-label--/g) || []).length, 1);
});

test('a release without track lengths names the field, with its label in the standard row and "No length" as a label', () => {
  const remote = { field: 'track length', missing: 2, total: 3, rows: [
    { disc_number: 1, track_number: 2, title_here: 'Part <II>', length_here: 309, title_musicbrainz: 'II' },
    { disc_number: 1, track_number: 3, title_here: 'Part III', length_here: null, title_musicbrainz: 'III' },
  ] };
  const item = { key: 'musicbrainz-album:a', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'a',
    name: 'Example', album_artist: 'Example Artist', problem_reasons: ['MBID: Remote info update needed'],
    musicbrainz_remote_lengths: remote };
  const { context } = loadContext({ item });
  context.buildUtilityAlbumArtbox = () => '<span class="artbox"></span>';

  const html = context.buildMusicBrainzAlbumProblemDetail(item);

  const label = html.indexOf('>MBID: Remote info update needed<');
  const told = html.indexOf('MusicBrainz has no track length');
  assert.ok(label > 0 && told > label, 'the label sits in the problem-label row above its explanation');
  assert.doesNotMatch(html, /Detected problems/, 'no per-track problems');
  assert.match(html.slice(0, told), /utility-album-problem-labels/);
  assert.match(html.slice(told), /MusicBrainz has no track length for 2 of this release's 3 tracks\. Missing on MusicBrainz: track length\./);
  for (const cells of [/data-cdt-column="remoteLength"[^>]*><span[^>]*alert-label--info"[^>]*>No length</g, /On MusicBrainz: <span[^>]*alert-label--info"[^>]*>No length</g]) {
    assert.equal((html.match(cells) || []).length, 2, 'the desktop column and the phone row each hold it once a track');
  }
  assert.match(html, /Part &lt;II&gt;/);
  assert.match(html, />5:09</);
  // No "has no info" explanation for an album that has a release.
  assert.doesNotMatch(html, /Not on MusicBrainz/);
});

test('every album detail draws its name as the link that opens Album Details, from one header', () => {
  const item = { key: 'musicbrainz-album:a', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'a',
    name: 'Example <One>', album_artist: 'Example Artist', year: 1999, problem_reasons: ['MBID: Album not found'] };
  const { context } = loadContext({ item });
  context.buildUtilityAlbumArtbox = () => '<span class="artbox"></span>';
  const link = '<h3 class="utility-detail-title"><button class="ui-text-link" type="button" data-open-problematic-album-details="1">Example &lt;One&gt;</button></h3>';

  assert.ok(context.buildMusicBrainzAlbumProblemDetail(item).includes(link), 'a detail listed by a MusicBrainz label alone');
  const header = context.buildUtilityAlbumDetailHeaderHtml({ cover: '<i></i>', title: 'Example <One>', artist: 'A & B', year: null });
  assert.ok(header.includes(link));
  assert.match(header, /<div class="utility-detail-meta">A &amp; B<\/div>\s*<div class="utility-detail-meta">Year: Unknown<\/div>/);
  assert.doesNotMatch(header, /utility-detail-header-actions/, 'no empty actions box');

  // The label-only item is no album of the list's own: it opens by its album's key; an ordinary album opens as it is.
  const target = context.problematicAlbumDetailsTarget(item);
  assert.equal(JSON.stringify(target), JSON.stringify({ album_key: 'a', key: 'a', title: 'Example <One>', preview_only: true, tracks: [] }));
  const ordinary = { key: 'album-key', name: 'Plain', musicbrainz_album_key: 'album-key', problem_reasons: ['Missing year'] };
  assert.equal(context.problematicAlbumDetailsTarget(ordinary), ordinary);
});

test('a button that opens MusicBrainz shows the MusicBrainz badge, never the generic external icon', () => {
  const { context } = loadContext({});

  const enabled = context.buildMusicBrainzExternalLinkHtml('https://musicbrainz.org/artist/00000000-0000-4000-8000-000000000001', 'Open Example on MusicBrainz');
  const disabled = context.buildMusicBrainzExternalLinkHtml('', 'Open entered artist on MusicBrainz', { disabled: true, className: 'search-field-button' });

  for (const html of [enabled, disabled]) {
    assert.match(html, /ui-external-link--musicbrainz/);
    assert.match(html, /<span class="action-button__icon ui-external-link__icon" aria-hidden="true"><\/span>/);
    assert.doesNotMatch(html, /ui-icon--external|<svg/);
  }
  assert.match(disabled, /search-field-button/);
  assert.match(disabled, /disabled/);
});

test('what MusicBrainz lacks is sorted by kind under section headings, and the label keeps its one filter name', () => {
  const { context } = loadContext({});
  const label = 'MBID: Remote info update needed';
  const lengths = { field: 'track length', missing: 1, total: 1, rows: [{ disc_number: 1, track_number: 1, title_here: 'Example' }] };
  const genreOnly = { key: 'g', problem_reasons: [label], musicbrainz_remote_reasons: ['genre'] };
  const copied = { album_key: 'b', release_mbid: '0b6f1c1e-52a4-4a53-9c1d-6f0e6a4f7d21', tracks: [{ disc: 1, position: 2, title: 'Example', length_s: 200, local_s: 180 }] };
  const both = { key: 'b', problem_reasons: ['Missing cover art', label], musicbrainz_remote_reasons: ['genre'],
    musicbrainz_copied_lengths: copied, musicbrainz_remote_lengths: lengths };
  const lengthsOnly = { key: 'l', problem_reasons: [label], musicbrainz_remote_lengths: lengths };
  const heading = (title) => `<h4 class="utility-section-heading"><span class="utility-detail-section-title">${title}</span><span class="gallery-divider__line" aria-hidden="true"></span></h4>`;
  const kinds = (album) => [...context.buildMusicBrainzAlbumSectionsHtml(album).matchAll(/data-musicbrainz-remote-kind="([a-z]+)"/g)].map((match) => match[1]);

  const genre = context.buildMusicBrainzAlbumSectionsHtml(genreOnly);
  assert.ok(genre.includes(`<div data-musicbrainz-remote-kind="genre">${heading('Genre')}<p class="utility-detail-meta" data-musicbrainz-remote-genre>MusicBrainz has no genre for this album.</p></div>`));
  assert.deepEqual(kinds(genreOnly), ['genre']);
  assert.deepEqual(kinds(both), ['genre', 'lengths', 'copied'], 'the kinds in one order');
  const sections = context.buildMusicBrainzAlbumSectionsHtml(both);
  assert.ok(sections.includes(`<div data-musicbrainz-remote-kind="lengths">${heading('Missing track lengths')}<p class="utility-detail-meta">MusicBrainz has no track length`));
  assert.ok(sections.includes(`<div data-musicbrainz-remote-kind="copied">${heading('Repeated track lengths')}`));
  assert.deepEqual(kinds(lengthsOnly), ['lengths']);
  assert.doesNotMatch(context.buildMusicBrainzAlbumSectionsHtml(lengthsOnly), /no genre|>Genre</);
  assert.deepEqual(kinds({ key: 'n', problem_reasons: ['Missing cover art'] }), [], 'no heading without something to list');

  for (const album of [genreOnly, both, lengthsOnly]) {
    assert.ok(Array.from(context.getAlbumProblemFilterReasons(album)).includes(label));
    assert.equal(context.albumMatchesProblemFilters(album, [label]), true);
  }
});

test('connected resources stand after an album\'s problems and are none of them', () => {
  // An album with nothing but the resources has no Detected problems section (utility-list-builders' heading).
  const { context } = loadContext({});
  context.state.utility.problemExclusionSelections = {};
  context.state.utility.proposalSelections = {};
  context.getVisibleProblemSuggestions = () => [];
  context.getIgnorableProblemRows = () => [];
  context.getIgnoredRepairRowKeys = () => [];
  context.normalizeProblemFilterReason = value => value;
  const sections = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['Missing cover art'], musicbrainz_album_key: 'k1' });
  assert.equal(sections, '');
  assert.doesNotMatch(context.buildDetectedProblemsHtml({ problem_reasons: ['Missing cover art'], musicbrainz_album_key: 'k1' }, sections), /Detected problems/);
  const source = read('music_app/static/js/runtime/utility-list-builders.js');
  assert.match(source, /buildAlbumFolderReviewHtml\(album\)\)\}\s*\$\{buildMatchedAlbumLinkHtml\(album\)\}/);
});

test('an opened album shows its MusicBrainz label with its other problems, its explanation after them', () => {
  const { context } = loadContext({});
  context.state.utility.problemExclusionSelections = {};
  context.state.utility.proposalSelections = {};
  context.getVisibleProblemSuggestions = () => [];
  context.getIgnorableProblemRows = () => [];
  context.getIgnoredRepairRowKeys = () => [];
  context.normalizeProblemFilterReason = value => value;
  const album = { key: 'k', problem_reasons: ['Missing cover art', 'MBID: Remote info update needed'],
    album_problem_rows: [{ reason: 'Missing cover art', row_key: 'r' }], track_problem_rows: [], allowed_actions: {},
    musicbrainz_remote_lengths: { field: 'track length', missing: 1, total: 1, rows: [
      { disc_number: 1, track_number: 1, title_here: 'One', length_here: 60, title_musicbrainz: 'One' }] } };

  const html = context.buildDetectedProblemsHtml(album, context.buildMusicBrainzAlbumSectionsHtml(album));

  assert.doesNotMatch(html, /Detected problems/, 'no per-track problems');
  const told = html.indexOf('MusicBrainz has no track length');
  const labels = html.slice(0, told);
  assert.match(labels, />Missing cover art</);
  assert.match(labels, />MBID: Remote info update needed</);
  assert.match(html.slice(told), /No length/);
});

test('an album without a matching MusicBrainz edition shows its label in the standard row', () => {
  const item = { key: 'musicbrainz-album:e', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'e',
    name: 'Example', album_artist: 'Example Artist', problem_reasons: ['MBID: Edition missing on MusicBrainz'] };
  const { context } = loadContext({ item });
  context.buildUtilityAlbumArtbox = () => '<span class="artbox"></span>';

  const html = context.buildMusicBrainzAlbumProblemDetail(item);

  const label = html.indexOf('>MBID: Edition missing on MusicBrainz<');
  assert.ok(label > html.indexOf('utility-album-problem-labels'));
  assert.doesNotMatch(html, /Detected problems/);
});

test('a partial album is listed as missing tracks: the partial-copy label is gone', () => {
  const { context } = loadContext();
  assert.equal(context.buildMusicBrainzLabelRowHtml({
    problem_reasons: ['MBID: Local album holds fewer tracks than every MusicBrainz edition'] }), '');
});

test('tracks with an unclear recording are listed with why, and each opens its Song info to name the recording', () => {
  const { context } = loadContext();
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Recordings unclear'], musicbrainz_unclear_recordings: {
    album_key: 'k1', release_mbid: 'r1', musicbrainz_url: 'https://musicbrainz.org/release/r1',
    tracks: [{ track_id: 31, disc: 1, position: 2, title: 'Paper <Boats>', reason: 'length_conflict' },
      { track_id: 32, disc: 1, position: 2, title: 'Low Tide', reason: 'position_unclear' },
      { track_id: 33, disc: 1, position: 3, title: 'Night Ferry', reason: 'credit_conflict' },
      { track_id: 34, disc: 1, position: 4, title: 'Tin Roof', reason: 'recording_missing' },
      { track_id: 35, disc: 1, position: 5, title: 'Salt Road', reason: 'provider_exhausted' }] } });
  // The shared button, as a text link.
  assert.match(html, /<button[^>]*class="[^"]*ui-button[^"]*ui-text-link[^"]*"[^>]*data-open-song-info="31"[^>]*>(<span[^>]*>)?Paper &lt;Boats&gt;</);
  assert.match(html, /data-open-song-info="32"[^>]*>(<span[^>]*>)?Low Tide</);
  assert.match(html, /MusicBrainz has another length at this place/);
  assert.match(html, /Its place on the edition is unclear/);
  assert.match(html, /MusicBrainz has another artist at this place/);
  assert.match(html, /The edition has no recording at this place/);
  assert.match(html, /MusicBrainz did not answer in several attempts/);
  assert.match(html, /The recording of these tracks is not known\./);
});

test('the unclear-recordings table says what is proposed per row: a title where lengths agree in place, a place where they show another order', () => {
  const { context } = loadContext();
  const cells = (html) => html.split('<span class="utility-detail-evidence')[0].split('<details')[0].match(/<div role="row" class="compact-data-table-row[\s\S]*?(?=<div role="row"|$)/g)
    .map((row) => row.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim());
  const detail = (finding, tracks) => context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Recordings unclear'],
    musicbrainz_unclear_recordings: { album_key: 'k1', release_mbid: 'r1', musicbrainz_url: 'https://musicbrainz.org/release/r1', finding, tracks } });
  const words = (html) => html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  const renamed = detail('rename', [
    { track_id: 31, disc: 1, position: 1, title: 'Paper Boats', reason: 'title_conflict', seconds: 200, release_title: 'Low <Tide>', release_seconds: 201,
      proposed: { field: 'title', old: 'Paper Boats', new: 'Low <Tide>' } },
    { track_id: 32, disc: 1, position: 2, title: 'night ferry', reason: 'title_conflict', seconds: 250, release_title: 'Night Ferry', release_seconds: 250 }]);
  assert.match(renamed, /Same lengths in place; MusicBrainz has other titles for these tracks\./);
  assert.match(renamed, /#[\s\S]*Your track[\s\S]*On MusicBrainz[\s\S]*Length[\s\S]*Proposed/);
  const [first, second] = cells(renamed);
  assert.match(first, /^1 Paper Boats Low &lt;Tide&gt; 3:20 Track title: Paper Boats \u2192 Low &lt;Tide&gt;$/);
  // Titles that agree are not marked, and a row with nothing proposed says why it is listed.
  assert.match(second, /^2 night ferry Night Ferry 4:10 MusicBrainz has another title at this place$/);
  assert.equal((renamed.match(/alert-label--warning/g) || []).length, 1, 'only the differing title; lengths within two seconds agree');
  // A phone stacks it as it does every other table.
  assert.match(renamed, /data-cdt-mobile="stack"/);
  // What the finding rests on, and what the tracks were compared with.
  assert.match(words(renamed), /Evidence All 2 lengths What was looked at \(1\) .*The album\u2019s MusicBrainz release 2 tracks compared$/);
  assert.match(renamed, /href="https:\/\/musicbrainz\.org\/release\/r1"/);
  const reordered = detail('reorder', [
    { track_id: 31, disc: 1, position: 3, title: 'Paper Boats', reason: 'length_conflict', seconds: 300, release_title: 'Paper Boats', release_seconds: 200,
      proposed: { field: 'position', old: 3, new: 5 } }]);
  assert.match(reordered, /The lengths show these files stand in another order than the release\./);
  assert.match(cells(reordered)[0], /^3 Paper Boats Paper Boats 5:00 3:20 Position: 3 \u2192 5$/);
  assert.doesNotMatch(reordered, /Track title:/);
  assert.match(reordered, /data-open-song-info="31"/);
  // Another length, and another artist: both sides are named, never only that they differ.
  const [length, artist] = cells(detail(null, [
    { track_id: 31, disc: 1, position: 1, title: 'Paper Boats', reason: 'length_conflict', seconds: 300, release_title: 'Paper Boats', release_seconds: 200 },
    { track_id: 32, disc: 1, position: 2, title: 'Track 02', reason: 'credit_conflict', seconds: 250, release_title: 'Night Ferry', release_seconds: 250,
      artist: 'Paper Kites <Club>', release_artist: 'Amberline' }]));
  assert.match(length, /^1 Paper Boats Paper Boats 5:00 3:20 MusicBrainz has another length at this place$/);
  assert.doesNotMatch(detail(null, [{ track_id: 31, disc: 1, position: 1, title: 'Paper Boats', reason: 'title_conflict' }]), /Evidence/, 'nothing found, nothing it rests on');
  assert.match(artist, /^2 Track 02 Night Ferry 4:10 Artist on MusicBrainz: Amberline; in your file: Paper Kites &lt;Club&gt;$/);
});

test('an album without a type gets one from Problematic Files: its label ends, and it leaves the list only with no other problem', async () => {
  const label = 'MBID: Unknown album type';
  const item = (key, reasons = [label]) => ({ key: `musicbrainz-album:${key}`, musicbrainz_album_key: key, name: key, problem_reasons: reasons });
  const { context, renders } = loadContext({ item: item('odd-tape') });
  const opened = [];
  let saved = null;
  let allowed = true;
  context.openGalleryAlbumTypeEditor = async (album) => { opened.push([album.key, album.type_key]); return saved; };
  context.window.AlbumHavenCapabilities = { allows: (action) => allowed && action === 'library.artist_subsections.manage' };
  context.musicBrainzCorrectionListItems = () => []; // musicbrainz-corrections.js: no album is listed only for a correction
  const html = context.buildMusicBrainzAlbumSectionsHtml(item('odd-tape'));
  assert.equal(html.match(/data-choose-album-type="odd-tape"/g).length, 1);
  assert.match(html, />Choose type</);
  allowed = false;
  assert.doesNotMatch(context.buildMusicBrainzAlbumSectionsHtml(item('odd-tape')), /data-choose-album-type/, 'no button that would be refused');
  const listed = () => JSON.parse(JSON.stringify(context.state.utility.problematicFiles)).map((row) => [row.musicbrainz_album_key, row.problem_reasons]);
  const press = { type: 'click', preventDefault() {}, target: { closest: (selector) => (selector === '[data-choose-album-type]' ? {} : null) } };
  assert.equal(context.handleMusicBrainzArtistProblemEvent(press), true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(opened, [['odd-tape', 'unknown']], 'the editor saves by the library\'s album key');
  assert.deepEqual([listed(), renders.length], [[['odd-tape', [label]]], 0], 'Cancel changes nothing');
  saved = { type_key: 'demo', release_key: 'album:1', type_chosen: true };
  context.state.utility.problematicFiles = [item('odd-tape'), item('loose-tape', ['Missing year', label])];
  await context.chooseProblematicAlbumType(item('loose-tape'));
  assert.deepEqual(listed(), [['odd-tape', [label]], ['loose-tape', ['Missing year']]]);
  await context.chooseProblematicAlbumType(item('odd-tape'));
  assert.deepEqual([listed(), renders.length], [[['loose-tape', ['Missing year']]], 2]);
});

test('MusicBrainz labels are red for a problem and yellow for a suggestion or a MusicBrainz-side gap, wherever they show', () => {
  const { context } = loadContext();
  const red = ['MBID: Missing tracks', 'MBID: Missing CD', 'MBID: Extra local tracks',
    'MBID: Edition missing on MusicBrainz', 'MBID: Album not found', 'File may be cut off'];
  const yellow = ['MBID: Tracks need combining', 'MBID: Remote info update needed', 'MBID: Artist undecided',
    'MBID: Rare edition', 'File split suggested',
    "Track from a release you don't have", 'MBID: Bonus disc of another album', 'MBID: Edition split across albums',
    'MBID: Lengths differ slightly', 'Discogs: Missing the album', 'Discogs: Missing the edition',
    'MBID: Recordings unclear', 'MBID: Unknown album type', 'Cover looks wrong'];
  const colour = (html, text) => html.match(new RegExp(`alert-label--(\\w+)"[^>]*>${context.escapeHtml(text)}<`))?.[1];
  // In the album's MusicBrainz label row.
  const row = context.buildMusicBrainzLabelRowHtml({ problem_reasons: [...red, ...yellow],
    musicbrainz_artist_undecided: { candidates: [] } });
  for (const text of red) assert.equal(colour(row, text), 'error', text);
  for (const text of yellow) assert.equal(colour(row, text), 'warning', text);
  const info = 'MBID: Lineup unknown';
  assert.equal(colour(context.buildMusicBrainzLabelRowHtml({ problem_reasons: [info] }), info), 'info', 'it only informs');
  assert.match(context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: [info] }), /Neither MusicBrainz, Discogs nor the web pages found name anybody who plays or sings/);
  // As a stored album problem (an ignorable pill), a MusicBrainz label keeps its colour; any other problem stays red.
  assert.equal(context.musicBrainzLabelSeverity('MBID: Rare edition'), 'warning');
  assert.equal(context.musicBrainzLabelSeverity('MBID: Missing CD'), 'error');
  assert.equal(context.musicBrainzLabelSeverity('Missing year'), 'error');
  // "Different album suggested" waits for approval: not a label yet.
  assert.equal(context.buildMusicBrainzLabelRowHtml({ problem_reasons: ['Different album suggested'] }), '');
});

test('a suggested value wraps inside its label; a problem label never does', () => {
  const source = read('music_app/static/js/runtime/utility-list-builders.js');
  const suggestion = source.slice(source.indexOf("(suggestions.length ? `<span class=\"utility-suggestion-labels\""), source.indexOf("buildDuplicateOtherCopiesHtml(album, row)"));
  assert.equal((suggestion.match(/buildAlertLabelHtml\(\{/g) || []).length, 2);
  assert.equal((suggestion.match(/wrap: true/g) || []).length, 2);
  const corrections = read('music_app/static/js/runtime/musicbrainz-corrections.js');
  assert.match(corrections, /mb: buildAlertLabelHtml\(\{ severity: 'info', message: row\.proposed_value, wrap: true \}\)/);
});

const GROUP_MBID = '00000000-0000-4000-8000-0000000000e1';

test('a rare edition says what makes it rare, then the releases suggested in its place', () => {
  const { context } = loadContext();
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Rare edition'] });
  assert.match(html, /<p class="utility-detail-meta">This album matches a rare edition: a bootleg, a pseudo-release or an unofficial release\. It is kept as it is\.<\/p>/);
  assert.doesNotMatch(html, /utility-detected-table/, 'no suggestion stored: the text alone');
  assert.equal(context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Missing CD'] }), '');
  // The matcher's suggested releases follow the text, as the suggested-releases detail lists them (its evidence
  // wording is MusicBrainz Info's).
  context.musicBrainzSuggestionEvidence = () => 'Title and 9 tracks agree';
  const suggestion = { release_group_mbid: GROUP_MBID, title: 'Quiet <Album>', year: 2004, title_agrees: true,
    tracks_agree: 9, track_count: 9, musicbrainz_url: `https://musicbrainz.org/release-group/${GROUP_MBID}` };
  const listed = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Rare edition'],
    musicbrainz_rare_suggestions: [suggestion] });
  const table = context.buildMusicBrainzSuggestedReleasesHtml([suggestion], {
    id: 'problematic-musicbrainz-rare-suggestions', ariaLabel: 'Suggested MusicBrainz releases' });
  assert.ok(table.includes('Quiet &lt;Album&gt;') && table.includes(`href="https://musicbrainz.org/release-group/${GROUP_MBID}"`));
  assert.ok(listed.indexOf('It is kept as it is.</p>') < listed.indexOf(`<div class="utility-detected-table">${table}</div>`));
});

test('an album of one file holding a whole release suggests splitting it', () => {
  const { context } = loadContext();
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['File split suggested'],
    musicbrainz_one_file: { album_key: 'k', release_mbid: GERMAN, track_count: 9, total_seconds: 3137,
      musicbrainz_url: `https://musicbrainz.org/release/${GERMAN}` } });
  assert.match(html, /<p class="utility-detail-meta">This file is the whole release by length \(52:17\)\. Split it into its 9 tracks\?<\/p>/);
  assert.doesNotMatch(html, /utility-detected-actions|musicbrainz\.org/, 'the release page is the header\'s to link');
});

test('a web page that is the album with a difference says so, and shows where each track begins in joined files', () => {
  const { context } = loadContext();
  const page = { url: 'https://pages.example/amber', site: 'pages.example', kind: 'missing', note: '2 tracks of 9 missing.', tracks: [] };
  const missing = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Missing tracks'], musicbrainz_web_match: page });
  assert.match(missing, /MusicBrainz lacks this album; .*https:\/\/pages\.example\/amber.* has it\. 2 tracks of 9 missing\.<\/p>/);
  assert.doesNotMatch(missing, /utility-detected-table/);
  const track = (title, file, start_s) => ({ title, file, file_disc: 1, start_s, length_s: 200 });
  const joined = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['File split suggested'], musicbrainz_web_match: { ...page,
    kind: 'joined', note: '3 tracks in 2 files.', tracks: [track('Dawn <1>', 1, 0), track('Harbor', 1, 200), track('Engine', 2, 0)] } });
  assert.ok(joined.includes('Dawn &lt;1&gt;') && joined.includes('3:20') && joined.includes('3 tracks in 2 files.'));
});

test('an edition MusicBrainz lacks says where it is known', () => {
  const { context } = loadContext();
  const reasons = ['MBID: Edition missing on MusicBrainz'];
  const discogs = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: reasons,
    musicbrainz_edition_missing: { source: 'discogs_edition', discogs_url: 'https://www.discogs.com/release/14129724' } });
  assert.match(discogs, /<p class="utility-detail-meta">MusicBrainz lacks this edition; Discogs has it\.<\/p>/);
  assert.doesNotMatch(discogs, /utility-detected-actions|discogs\.com/, 'the Discogs page is the header\'s to link');
  const files = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: reasons,
    musicbrainz_edition_missing: { source: 'files_edition', discogs_url: null } });
  assert.match(files, /<p class="utility-detail-meta">MusicBrainz lacks this edition; your files hold it\.<\/p>/);
  assert.doesNotMatch(files, /discogs|utility-detected-actions/);
});

test('the cover of an album listed by a label alone opens in the cover lightbox, and an album without one does nothing', () => {
  const item = { key: 'musicbrainz-album:a', entity_kind: 'musicbrainz_album', name: 'Example', album_artist: 'Example Artist',
    problem_reasons: [] };
  const { context } = loadContext({ item });
  let cover = '/covers/example?size=thumb';
  context.buildAlbumDisplayCoverUrl = () => cover;
  context.buildAlbumLightboxCoverUrl = () => (cover ? '/covers/example' : '');
  vm.runInContext(read('music_app/static/js/runtime/album-artbox.js'), context);

  const html = context.buildMusicBrainzAlbumProblemDetail(item);
  // The shared artbox trigger: the full picture is named, not loaded, until the lightbox opens.
  assert.match(html, /<div class="utility-detail-cover"><button type="button" class="utility-artbox-trigger" data-open-lightbox="1" data-cover-src="\/covers\/example" data-cover-alt="Album cover for Example" aria-label="Enlarge Album cover for Example">/);
  assert.equal((html.match(/src="\/covers\/example\?size=thumb"/g) || []).length, 1);
  assert.doesNotMatch(html, /<img[^>]* src="\/covers\/example"/);

  cover = '';
  const none = context.buildMusicBrainzAlbumProblemDetail(item);
  assert.doesNotMatch(none, /data-open-lightbox|utility-artbox-trigger/);
  assert.match(none, /data-album-artbox-state="missing"/);
});

test('a detail links the pages its findings name once, in its header, Discogs before MusicBrainz', () => {
  const release = `https://musicbrainz.org/release/${GERMAN}`;
  const discogs = 'https://www.discogs.com/release/14129724';
  const link = (service, href) => `<a class="ui-external-link ui-external-link--${service} ui-external-link--icon-only" href="${href}"`;
  const item = (findings) => ({ key: 'musicbrainz-album:a', entity_kind: 'musicbrainz_album', name: 'Example',
    album_artist: 'Example Artist', problem_reasons: [], ...findings });
  const detail = (findings) => {
    const { context } = loadContext({ item: item(findings) });
    context.buildUtilityAlbumArtbox = () => '<span class="artbox"></span>';
    const html = context.buildMusicBrainzAlbumProblemDetail(item(findings));
    const [header, body] = html.split('<div class="utility-album-problem-labels">');
    assert.doesNotMatch(body, /ui-external-link--(?:discogs|musicbrainz)|utility-detected-actions/, 'nothing below the header');
    return header;
  };
  const gaps = { musicbrainz_edition_gaps: { musicbrainz_url: release, missing_tracks: [], missing_discs: [] } };
  const missing = { musicbrainz_edition_missing: { source: 'discogs_edition', discogs_url: discogs } };
  const actions = '<div class="utility-detail-header-actions"><div class="utility-detail-service-actions">';

  assert.ok(detail({ ...gaps, ...missing }).includes(`${actions}${link('musicbrainz', release)}`));
  const both = detail({ ...gaps, ...missing });
  assert.ok(both.indexOf(link('musicbrainz', release)) < both.indexOf(link('discogs', discogs)));
  assert.equal(both.split('ui-external-link--icon-only').length - 1, 2);
  const onlyMusicBrainz = detail(gaps);
  assert.ok(onlyMusicBrainz.includes(`${actions}${link('musicbrainz', release)}`) && !onlyMusicBrainz.includes('discogs'));
  const onlyDiscogs = detail(missing);
  assert.ok(onlyDiscogs.includes(`${actions}${link('discogs', discogs)}`) && !onlyDiscogs.includes('musicbrainz.org'));
  assert.doesNotMatch(detail({}), /utility-detail-header-actions/, 'no page named: no empty button row');

  // The album detail's own header keeps its two buttons: each opens the named page, else searches for the album.
  const { context } = loadContext();
  const search = context.buildDetailServiceLinksHtml({ name: 'Example' }, { search: true });
  assert.match(search, /aria-label="Find on MusicBrainz"[^]*aria-label="Find on Discogs"/);
  const named = context.buildDetailServiceLinksHtml({ name: 'Example', ...gaps, ...missing }, { search: true });
  assert.ok(named.startsWith(link('musicbrainz', release)) && named.includes(link('discogs', discogs)));
  assert.doesNotMatch(named, /Find on/);
});

test('an album holding one disc of an edition names the album holding the other and the choice', () => {
  const { context } = loadContext();
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Edition split across albums'],
    musicbrainz_edition_parts: { disc_number: 1, total_discs: 2,
      others: [{ album_key: 'a::b', title: 'Harbor <Lights>', disc_number: 2 }] } });
  assert.match(html, /<p class="utility-detail-meta">This album is CD 1 of a 2-CD edition\. CD 2 is your album &quot;Harbor &lt;Lights&gt;&quot;\. No album of yours holds the whole edition\. Combine them to keep the edition as one album, or leave them as they are\.<\/p>/);
  const three = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Edition split across albums'],
    musicbrainz_edition_parts: { disc_number: 2, total_discs: 3, others: [
      { album_key: 'a::b', title: 'First', disc_number: 1 }, { album_key: 'a::c', title: 'Third', disc_number: 3 }] } });
  assert.match(three, /This album is CD 2 of a 3-CD edition\. CD 1 is your album &quot;First&quot;; CD 3 is your album &quot;Third&quot;\. No album/);
});

test('two halves of one disc say the album holds part of it and name the rest', () => {
  const { context } = loadContext();
  const reasons = ['MBID: Edition split across albums'];
  const twoCd = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: reasons, musicbrainz_edition_parts: {
    disc_number: 2, total_discs: 2, others: [{ album_key: 'a::b', title: 'Second Half', disc_number: 2 }] } });
  assert.match(twoCd, /<p class="utility-detail-meta">This album holds part of CD 2 of its edition; the rest of it is your album &quot;Second Half&quot;\. No album of yours holds the whole edition\. Combine them to keep the edition as one album, or leave them as they are\.<\/p>/);
  const oneCd = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: reasons, musicbrainz_edition_parts: {
    disc_number: 1, total_discs: 1, others: [{ album_key: 'a::b', title: 'Second Half', disc_number: 1 }] } });
  assert.match(oneCd, /This album holds part of the album; the rest of it is your album &quot;Second Half&quot;\. No album/);
  const three = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: reasons, musicbrainz_edition_parts: {
    disc_number: 1, total_discs: 1, others: [{ album_key: 'a::b', title: 'B', disc_number: 1 },
                                             { album_key: 'a::c', title: 'C', disc_number: 1 }] } });
  assert.match(three, /the rest of it is your albums &quot;B&quot; and &quot;C&quot;\. No album/);
});

test('an album research could not settle shows its label, what was found and what could replace it', () => {
  const { context } = loadContext();
  const research = { asked_state: null, verdict: 'not_found', searches: 1, reason: 'No page lists it.', check_note: null, pages: [], related: [],
    replacements: [{ url: 'https://example.org/box', artist: 'Amberline', title: 'Box', year: 2001 }] };
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Album not found'], musicbrainz_research: research });

  const text = html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
  assert.match(text, /Not found on the web No page lists it\. Could replace it .*Box Amberline \u00b7 2001/);
  assert.match(html, /<a class="ui-external-link ui-external-link--icon-only[^>]*href="https:\/\/example\.org\/box"[^>]*aria-label="Open Box on example\.org"/);
  assert.match(text, /What was looked at \(1\) 1 web search/);
  assert.doesNotMatch(text, /Suggested web pages/);
  assert.equal(context.musicBrainzLabelSeverity('MBID: Album not found'), 'error');
  assert.equal(context.musicBrainzLabelSeverity('MBID: Match not confirmed'), 'warning');
  assert.match(context.buildMusicBrainzLabelRowHtml({ problem_reasons: ['MBID: Match not confirmed'] }), /MBID: Match not confirmed/);
});

test('an album whose missing cover was searched for keeps its label, with one suggestion beside it', () => {
  const { context } = loadContext();
  Object.assign(context, { getVisibleProblemSuggestions: () => [], getIgnoredRepairRowKeys: () => [], getIgnorableProblemRows: () => [] });
  const html = (album) => context.buildDetectedProblemsHtml({ problem_reasons: ['Missing cover art'], ...album });
  const suggestion = /alert-label--info[^>]*>.*Found no cover for the album/s;

  assert.match(html({ cover_not_found: true }), /Missing cover art/);
  assert.match(html({ cover_not_found: true }), suggestion);
  assert.doesNotMatch(html({}), suggestion);
  assert.doesNotMatch(html({ cover_not_found: true, problem_reasons: ['Poor art quality'] }), suggestion);
});

test('an album whose cover looks wrong keeps a short label and tells the rest in its body, from parts every detail shares', () => {
  const { context } = loadContext();
  Object.assign(context, { getVisibleProblemSuggestions: () => [], getIgnoredRepairRowKeys: () => [], getIgnorableProblemRows: () => [],
    buildRemoteCoverLookupImageUrl: (url, _key, { preview }) => `/remote?preview=${preview}&url=${encodeURIComponent(url)}`,
    buildAlbumArtboxHtml: ({ state, coverHtml }) => `<span class="album-artbox album-artbox--${state}">${coverHtml}</span>` });
  const album = { name: 'Low <Tide>', album_artist: 'Harbourline', problem_reasons: ['Cover looks wrong'],
    cover_doubt: 'The picture names <another> album. Its lettering differs. A third remark follows. The verdict is wrong.',
    cover_suggestion: { checked_at: '2031-03-04T12:00:00+00:00', places: ['Cover Art Archive', 'the web'], cover: {
      id: `release:${GERMAN}`, url: 'https://images.example/full.jpg', thumbnail_url: 'https://images.example/small.jpg',
      source: 'Cover Art Archive', width: 1400, height: 1390, year: 2001, page_url: `https://musicbrainz.org/release/${GERMAN}` } } };
  const labels = context.buildDetectedProblemsHtml(album);
  assert.match(labels, /alert-label--warning[^>]*>.*Cover looks wrong/s);
  assert.doesNotMatch(labels, /names|alert-label--info/, 'a sentence is no label');

  const html = context.buildMusicBrainzAlbumSectionsHtml(album);
  const order = ['The cover looks wrong</strong>', 'aria-label="Suggested cover"', 'Search for it:', 'What was looked at (3)', 'Open Cover Look Up'].map((part) => html.indexOf(part));
  assert.ok(order.every((place, index) => place > (index ? order[index - 1] : -1)), String(order));
  assert.match(html, /<p class="on-page-alert__message">The picture names &lt;another&gt; album\. Its lettering differs\.<\/p>/);
  assert.match(html, /<img src="\/remote\?preview=true&amp;url=https%3A%2F%2Fimages\.example%2Fsmall\.jpg" alt="Suggested cover for Low &lt;Tide&gt;" loading="lazy"/);
  assert.match(html, /<strong>Cover Art Archive<\/strong><span class="musicbrainz-identity-evidence">1400 \u00d7 1390 \u00b7 2001<\/span>/);
  assert.match(html, /Evidence<\/span><span[^>]*>Cover of your release</);
  assert.equal(html.split(`href="https://musicbrainz.org/release/${GERMAN}"`).length, 3, 'beside the suggestion and among what was looked at');
  assert.match(html, /The cover you have<\/span><span class="utility-detail-looked-at__detail">Checked on [^<]*2031/);
  // One suggestion is nothing to choose between; the one action is the solid button.
  assert.doesNotMatch(html, /<input|javascript:/);
  assert.equal(html.match(/<button/g).length, 1);
  assert.match(html, /utility-detected-actions--in-text"><button[^>]*utility-detail-apply[^>]*data-open-problematic-cover-lookup="1"/);
  assert.doesNotMatch(context.buildMusicBrainzAlbumSectionsHtml({ ...album, problem_reasons: ['Missing year'] }), /Cover Look Up/);
});

test('a suggested cover names what proves it and links its page, whichever site it is from', () => {
  const { context } = loadContext();
  context.buildRemoteCoverLookupImageUrl = (url) => url;
  const html = (cover) => context.buildWrongCoverDetailHtml({ name: 'Low Tide', cover_suggestion: { cover: { url: 'https://images.example/a.jpg', ...cover } } });
  const evidence = (id) => /Evidence<\/span><span[^>]*>([^<]+)</.exec(html({ id }))[1];
  assert.deepEqual(['release:x', 'release_group:x', 'edition:x', 'web:x', 'toString:x'].map(evidence),
    ['Cover of your release', 'The album\u2019s main cover', 'Cover of another edition', 'Checked', 'Checked']);
  assert.match(html({ id: 'edition:x', page_url: 'https://www.discogs.com/release/77' }), /ui-external-link--discogs ui-external-link--icon-only" href="https:\/\/www\.discogs\.com\/release\/77"/);
  assert.match(html({ id: 'web:x', page_url: 'https://pages.example/a' }), /<li><a class="album-details-service-link [^>]*href="https:\/\/pages\.example\/a"[^>]*><svg[\s\S]*?<\/svg><span[^>]*>The suggested cover</);
  assert.doesNotMatch(html({ id: 'web:x', page_url: 'javascript:alert(1)' }), /javascript:/);
  // An item stored before the suggestion was named: the verdict, the searches and the way on still stand.
  const bare = context.buildWrongCoverDetailHtml({ name: 'Low Tide', problem_reasons: ['Cover looks wrong'], cover_doubt: 'It names another album.' });
  assert.match(bare, /The cover looks wrong[\s\S]*It names another album\.[\s\S]*Search for it:[\s\S]*Open Cover Look Up/);
  assert.doesNotMatch(bare, /Suggested cover|<img/);
  // Without the right to look covers up there is no button that does nothing.
  context.window.AlbumHavenCapabilities = { allows: () => false };
  assert.doesNotMatch(context.buildWrongCoverDetailHtml({ name: 'Low Tide', problem_reasons: ['Cover looks wrong'] }), /<button/);
});

test('Cover Look Up opens with the files of an album that is listed by its labels alone', async () => {
  const listed = { key: 'musicbrainz-album:amber', entity_kind: 'musicbrainz_album', musicbrainz_album_key: 'amber', name: "Amber's Cedar" };
  const open = async (item, { load, selected = item.key } = {}) => {
    const { context } = loadContext({ item });
    const seen = { loaded: [], opened: [], told: [] };
    Object.assign(context, {
      console: { ...console, error: () => {} }, getSelectedProblematicAlbum: () => ({ key: selected }),
      loadTrackModalAlbumDetails: async (key) => { seen.loaded.push(key); return load(); },
      openCoverLookupModal: (album) => seen.opened.push(album), showToast: (text) => seen.told.push(text),
    });
    await context.openProblematicCoverLookup(item);
    return seen;
  };
  const details = { key: 'amber', tracks: [{ path: 'Amberline/01.flac' }] };
  assert.deepEqual(await open(listed, { load: () => details }), { loaded: ['amber'], opened: [details], told: [] });
  // Another album was selected while it loaded: nothing opens over that one.
  assert.deepEqual(await open(listed, { load: () => details, selected: 'other' }), { loaded: ['amber'], opened: [], told: [] });
  assert.deepEqual(await open(listed, { load: () => { throw new Error('gone'); } }), { loaded: ['amber'], opened: [], told: ['Unable to load album details.'] });
  // An album listed with its files opens at once.
  const withFiles = { ...listed, key: 'amber', track_paths: ['Amberline/01.flac'] };
  assert.deepEqual(await open(withFiles), { loaded: [], opened: [withFiles], told: [] });
});

const fit = (extra = {}) => ({ title: 'Infancy', artist: 'Amberline', files: 7, listed: 11, same: 3, by_title: 0,
  apart: [{ title: 'Paper Lanterns', seconds: 73 }], apart_count: 1, has_lengths: true, from_search: false, ...extra });
const note = (extra = {}) => ({ asked_state: null, verdict: 'not_sure', searches: 16, provider: 'claude', reason: 'A review names several demos.', check_note: null,
  pages: [], related: [], replacements: [], ...extra });

test('pages with part of an unproven album are suggested as every other detail suggests, with what fits and what differs', () => {
  const { context } = loadContext();
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['MBID: Match not confirmed'], musicbrainz_research: note({ pages: [
    { url: 'https://amberline.bandcamp.com/album/infancy', site: 'Bandcamp', icon: '/static/images/icons/bandcamp-button-circle-aqua-64.png', fit: fit() },
    { url: 'http://wiki.example/a', site: 'wiki.example', fit: fit({ title: null, artist: null, same: 0, by_title: 6, apart: [], apart_count: 0, listed: 6, has_lengths: false }) },
    { url: 'https://uploads.example/a', site: 'uploads.example', fit: fit({ title: null, artist: null, listed: null, same: 5, by_title: 1, apart: [], apart_count: 0, from_search: true }) },
  ], related: [{ url: 'https://band.example/', site: 'band.example' }, { url: 'https://b.example/', site: 'b.example' }] }) });
  const text = html.replace(/<svg[\s\S]*?<\/svg>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

  assert.match(html, /^<section class="on-page-alert on-page-alert--info[^"]*on-page-alert--wrapped"/, 'the decision every detail begins with');
  assert.match(text, /^ No certain match A review names several demos\. Suggested web pages Evidence/);
  assert.match(text, /Infancy Amberline · Bandcamp · “Paper Lanterns” differs by 1:13 · 3 titles not on it · 7 other titles on it Evidence 3 of 7 lengths /);
  assert.match(text, /Track list wiki\.example · It gives no lengths · 1 title not on it Evidence 6 of 7 titles /);
  assert.match(text, /Single songs uploads\.example · It has single songs, not the album · Seen only in a search result Evidence 5 of 7 lengths 1 more by title /);
  assert.match(text, /What was looked at \(3\) 16 web searches by Claude band\.example Looked at, not proven to be this album b\.example Looked at/);
  assert.doesNotMatch(text, /did not open|Related pages/i);
  assert.match(html, /<a class="ui-external-link ui-external-link--icon-only[^>]*href="https:\/\/amberline\.bandcamp\.com\/album\/infancy"[^>]*aria-label="Open Infancy on Bandcamp"[^>]*><img [^>]*bandcamp-button/);
  assert.match(html, /<a class="ui-external-link ui-external-link--icon-only[^>]*href="https:\/\/uploads\.example\/a"[^>]*><svg/);
  assert.match(html, /<a class="ui-text-link[^>]*href="http:\/\/wiki\.example\/a"[^>]*>Open</);
  assert.match(html, /<a class="album-details-service-link album-details-service-link--web" href="https:\/\/band\.example\/"/);
  // It informs only.
  assert.doesNotMatch(html, /<button|<input|data-apply/);
});

test('text of a page in the note is never markup, and a doubted match says so', () => {
  const { context } = loadContext();
  const html = context.buildAlbumResearchNoteHtml(note({ asked_state: 'release', searches: 0, reason: '<img src=x>', pages: [
    { url: 'javascript:alert(1)', site: '<b>x</b>', fit: fit({ title: '<i>t</i>', apart: [{ title: '<u>s</u>', seconds: 5 }] }) }] }));

  assert.match(html, /It is not certain that the match is right</);
  assert.doesNotMatch(html, /<img|<b>|<i>|<u>|javascript:/);
  assert.equal(context.buildAlbumResearchNoteHtml(null), '');
});

test('an album MusicBrainz has no release of says so by its label, and with Discogs when it has the album', () => {
  const { context } = loadContext();
  context.canRequestMusicBrainzLookups = () => true;
  const discogsUrl = 'https://www.discogs.com/release/14129724';
  const lookedAt = (html) => html.slice(html.indexOf('What was looked at')).split('</ul>')[0].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  const album = (missing) => context.buildMusicBrainzAlbumSectionsHtml({ musicbrainz_album_key: 'k',
    problem_reasons: ['MBID: Album not found'], ...(missing ? { musicbrainz_edition_missing: missing } : {}) });
  assert.equal(lookedAt(album({ source: 'discogs_edition', discogs_url: discogsUrl })),
    'What was looked at (2) MusicBrainz No release fits this album Discogs It has this album');
  assert.doesNotMatch(album({ source: 'discogs_edition', discogs_url: discogsUrl }), new RegExp(`href="${discogsUrl}"`), 'the header has its link');
  assert.equal(lookedAt(album({ source: 'files_edition', discogs_url: null })), 'What was looked at (1) MusicBrainz No release fits this album');
  assert.doesNotMatch(album(), /Not on MusicBrainz/, 'the label says it');
  assert.match(album(), /data-musicbrainz-lookup-album="k"/, 'the look up stays');
});

test('the names the short tags replaced filter as them, and are no labels', () => {
  const { context } = loadContext();
  assert.equal(context.normalizeProblemFilterReason('MusicBrainz has no info'), 'MBID: Album not found');
  assert.equal(context.normalizeProblemFilterReason('MusicBrainz: artist undecided'), 'MBID: Artist undecided');
  assert.equal(context.buildMusicBrainzLabelRowHtml({
    problem_reasons: ['MusicBrainz has no info', 'MusicBrainz: artist undecided'] }), '');
});

test('the old "MBID: No matching edition" filters as "MBID: Edition missing on MusicBrainz", and is no label', () => {
  const { context } = loadContext();
  assert.equal(context.normalizeProblemFilterReason('MBID: No matching edition'), 'MBID: Edition missing on MusicBrainz');
  assert.equal(context.buildMusicBrainzLabelRowHtml({ problem_reasons: ['MBID: No matching edition'] }), '');
});

test('a filter for the retired "File rating mismatch" is dropped: it matches every album, as no filter does', () => {
  const { context } = loadContext();
  assert.equal(context.normalizeProblemFilterReason('File rating mismatch'), '');
  const album = { problem_reasons: ['Missing year'] };
  assert.equal(context.albumMatchesProblemFilters(album, ['File rating mismatch']), true);
  assert.equal(context.albumMatchesProblemFilters(album, ['File rating mismatch', 'Missing cover art']), false);
  assert.equal(context.albumMatchesProblemFilters(album, ['Missing year']), true);
});
