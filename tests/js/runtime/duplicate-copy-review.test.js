const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
function load() {
  const context = { escapeHtml, console };
  context.window = context;
  context.ButtonComponent = { ...require('../../../music_app/static/js/button-component.js'), renderButton: ({ label, className = '', attributes = {} }) => (
    `<button class="${className}" ${Object.entries(attributes).map(([key, value]) => `${key}="${escapeHtml(value)}"`).join(' ')}>${label}</button>`
  ) };
  vm.createContext(context);
  for (const file of ['compact-data-table.js', 'utility-list-builders.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context, { filename: file });
  }
  return context;
}
function album() {
  return { duplicate_copy_review: [
    { copy_number: 1, folder_name: '雪 <folder>', track_count: 1, total_duration_seconds: 65,
      tracks: [{ title: 'A <song>', file_name: '雪 & long filename.flac', track_number: 1,
        disc_number: 2, artist: 'A & B', year: 2024, duration_seconds: 65, format: 'FLAC',
        codec: null, bitrate: null, sample_rate: null, bit_depth: null }] },
    { copy_number: 2, folder_name: 'Other folder', track_count: 1, total_duration_seconds: 0,
      tracks: [{ title: 'Second', file_name: 'second.mp3', duration_seconds: 0, format: 'MP3',
        codec: 'mp3', bitrate: 320000, sample_rate: 44100, bit_depth: 16 }] },
  ], duplicate_sources: [{ folder_path: 'RAW_PRIVATE_CANARY', tracks: [{ title: 'RAW_TRACK_CANARY' }] }] };
}

test('review requires at least two DTO copies and never falls back to raw sources', () => {
  const c = load();
  for (const input of [null, {}, { duplicate_sources: album().duplicate_sources }, { duplicate_copy_review: [] },
    { duplicate_copy_review: album().duplicate_copy_review.slice(0, 1) }]) {
    assert.equal(c.buildDuplicateCopyReviewHtml(input), '');
  }
});

test('review renders real escaped DTO metadata in collapsed native disclosures without actions', () => {
  const c = load();
  const html = c.buildDuplicateCopyReviewHtml(album());
  assert.equal((html.match(/<details\b/g) || []).length, 2);
  assert.equal((html.match(/<summary\b/g) || []).length, 2);
  assert.doesNotMatch(html, /<details\b[^>]*\bopen(?:\s|=|>)/);
  for (const text of ['Copy 1', 'Copy 2', '雪 &lt;folder&gt;', 'A &lt;song&gt;', '雪 &amp; long filename.flac', 'A &amp; B', '2024', 'FLAC', 'MP3', '1:05', '0:00']) {
    assert.ok(html.includes(text), `Missing DTO presentation: ${text}`);
  }
  assert.match(html, /unknown|unavailable/i);
  assert.match(html, /data-cdt-column="number"[^>]*>2\.1</);
  assert.doesNotMatch(html, /Disc\s*2/);
  assert.match(html, /duplicate-copy-review__track-title[^>]*>A &lt;song&gt;<\/span><span class="duplicate-copy-review__meta duplicate-copy-review__path"/);
  assert.doesNotMatch(html, /RAW_PRIVATE_CANARY|RAW_TRACK_CANARY|<button\b|<audio\b|<a\b|onclick=|data-(?:delete|play|edit|open-folder)/i);
});

test('review uses the shared destructive icon only for exact referenced copies with both delete actions', () => {
  const c = load();
  const input = album();
  input.key = 'album:key';
  input.allowed_actions = { 'library.inventory.manage': true, 'library.covers.delete': true };
  input.duplicate_copy_review[0].copy_ref = 'dcr1.7.first';
  input.duplicate_copy_review[1].copy_ref = 'dcr1.7.second';

  const html = c.buildDuplicateCopyReviewHtml(input);

  assert.equal((html.match(/data-delete-duplicate-copy=/g) || []).length, 2);
  assert.match(html, /data-copy-ref="dcr1\.7\.first"/);
  assert.match(html, /data-copy-ref="dcr1\.7\.second"/);
  assert.match(html, /action-button--destructive/);
  assert.match(html, /aria-label="Permanently delete Copy 2 folder"/);
  assert.doesNotMatch(html, />Delete<\/button>/);
  for (const actions of [
    { 'library.inventory.manage': false, 'library.covers.delete': true },
    { 'library.inventory.manage': true, 'library.covers.delete': false },
  ]) {
    assert.doesNotMatch(c.buildDuplicateCopyReviewHtml({ ...input, allowed_actions: actions }), /data-delete-duplicate-copy/);
  }
});

test('review uses shared grouped table with seven desktop and two mobile columns', () => {
  const c = load();
  const configs = [];
  const realBuild = c.buildCompactDataTable;
  c.buildCompactDataTable = config => { configs.push(config); return realBuild(config); };
  c.buildDuplicateCopyReviewHtml(album());
  assert.equal(configs.length, 2);
  for (const config of configs) {
    assert.equal(config.mobile, 'grouped');
    assert.equal(config.mobileColumns, 'minmax(0,1.4fr) minmax(0,1fr)');
    assert.equal(config.columnsConfig.filter(column => column.visibility === 'desktop').length, 7);
    assert.equal(config.columnsConfig.filter(column => column.visibility === 'mobile').length, 2);
    assert.equal(config.rows.length, 1);
  }
  assert.equal(configs[0].rows[0].cells.number, '2.1');
});

test('review disclosure uses the enlarged centered shared chevron treatment', () => {
  const html = load().buildDuplicateCopyReviewHtml(album());
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/utilities.css'), 'utf8');
  assert.match(html, /utility-section-chevron[^>]*width="14" height="14"/);
  assert.match(css, /\.duplicate-copy-review__heading \.utility-section-chevron\s*\{[^}]*flex:\s*0 0 16px[^}]*align-self:\s*center[^}]*margin-top:\s*0/s);
});

test('distinct surface IDs have unique header references and replacement payload starts collapsed', () => {
  const c = load();
  const first = c.buildDuplicateCopyReviewHtml(album(), 'pf-review');
  const next = album();
  next.duplicate_copy_review.reverse();
  const second = c.buildDuplicateCopyReviewHtml(next, 'album-review');
  const combined = first + second;
  const ids = [...combined.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]);
  assert.equal(ids.length, new Set(ids).size);
  const labels = [...combined.matchAll(/aria-labelledby="([^"]+)"/g)].flatMap(match => match[1].split(/\s+/));
  assert.ok(labels.length > 0);
  for (const id of labels) assert.ok(ids.includes(id), `Unbound header ${id}`);
  assert.doesNotMatch(second, /<details\b[^>]*\bopen(?:\s|=|>)/);
  assert.ok(second.indexOf('Other folder') < second.indexOf('雪 &lt;folder&gt;'));
});

test('shared table emits grouped visibility for real headers and cells, retaining old modes', () => {
  const c = load();
  const base = { id: 'grouped', headers: 'visible', mobileColumns: 'minmax(0,1.4fr) minmax(0,1fr)',
    columnsConfig: [{ key: 'desktop', label: 'Desktop', visibility: 'desktop' },
      { key: 'mobile', label: 'Mobile', visibility: 'mobile' }],
    rows: [{ key: 'one', cells: { desktop: 'Desktop content', mobile: 'Mobile content' } }] };
  const html = c.buildCompactDataTable({ ...base, mobile: 'grouped' });
  assert.match(html, /data-cdt-mobile="grouped"/);
  assert.match(html, /--cdt-mobile-columns:\s*minmax\(0,1.4fr\) minmax\(0,1fr\)/);
  for (const visibility of ['desktop', 'mobile']) {
    assert.equal((html.match(new RegExp(`data-cdt-visibility="${visibility}"`, 'g')) || []).length, 2);
  }
  for (const mobile of ['stack', 'preserve']) {
    assert.match(c.buildCompactDataTable({ ...base, mobile }), new RegExp(`data-cdt-mobile="${mobile}"`));
  }
  assert.match(c.buildCompactDataTable({ ...base, rows: [], mobile: 'grouped', emptyHtml: 'No tracks' }), /data-cdt-empty>No tracks/);
});

test('review reads only the DTO and does not mutate immutable loaded payloads', () => {
  const c = load();
  const input = album();
  for (const field of ['duplicate_sources', 'tracks', 'path', 'folder_path']) {
    Object.defineProperty(input, field, { get() { throw new Error(`Raw field read: ${field}`); } });
  }
  function freeze(value) {
    if (!value || typeof value !== 'object') return;
    for (const child of Object.values(value)) freeze(child);
    Object.freeze(value);
  }
  freeze(input.duplicate_copy_review);
  assert.match(c.buildDuplicateCopyReviewHtml(input), /Copy 1/);
});

test('authorized DTO paths are escaped and missing duration is not rendered as zero', () => {
  const c = load();
  const input = album();
  for (const copy of input.duplicate_copy_review) {
    copy.total_duration_seconds = null;
    for (const track of copy.tracks) track.duration_seconds = null;
  }
  input.duplicate_copy_review[0].folder_path = '/authorized/<folder>';
  input.duplicate_copy_review[0].tracks[0].path = '/authorized/<folder>/雪 & song.flac';
  const html = c.buildDuplicateCopyReviewHtml(input);
  assert.ok(html.includes('/authorized/&lt;folder&gt;'));
  assert.ok(html.includes('/authorized/&lt;folder&gt;/雪 &amp; song.flac'));
  assert.doesNotMatch(html, /0:00/);
  assert.match(html, /unknown|unavailable/i);
});

test('actual Problematic Files detail composes the real shared review output', () => {
  const c = load();
  const actions = [];
  Object.assign(c, {
    state: { utility: {} },
    getProblematicAlbumDisplayValue: (_album, field) => field === 'album' ? 'Release' : 'Artist',
    getProblematicAlbumFileTypes: () => ['FLAC'],
    buildAlbumDisplayCoverUrl: () => '',
    getAvailableAlbumMoveActions: () => [],
    buildUtilityAlbumArtbox: () => '<span>Existing cover</span>',
    buildDetectedProblemsHtml: (_album, _musicBrainz, sections = '') => `<p>Existing problem list</p>${sections}`,
    ButtonComponent: { renderActionButton: (config) => { actions.push(config); return '<button>Existing action</button>'; } },
  });
  const input = album();
  const expected = c.buildDuplicateCopyReviewHtml(input);
  const actual = c.buildProblematicAlbumDetail(input);
  assert.ok(actual.includes(expected));
  assert.ok(actual.includes('Existing problem list'));
  assert.ok(actual.includes('Existing cover'));
  assert.equal((actual.match(/<details\b/g) || []).length, 2);
  const discogs = actions.find(action => action.attributes?.['data-find-on-discogs']);
  const musicbrainz = actions.find(action => action.attributes?.['data-open-musicbrainz-url']);
  assert.deepEqual([discogs.presentation, discogs.className, discogs.iconClass], ['bare', 'ui-external-link--discogs', 'ui-external-link__icon']);
  assert.deepEqual([musicbrainz.presentation, musicbrainz.className, musicbrainz.iconClass], ['bare', 'ui-external-link--musicbrainz', 'ui-external-link__icon']);
  assert.match(musicbrainz.attributes['data-open-musicbrainz-url'], /^https:\/\/musicbrainz\.org\/search\?/);
  assert.equal(discogs.icon, undefined);
});

function loadAlbumComposition() {
  const c = load();
  // The copy tabs come from their own components (album-details-components.js, album-track-table.js).
  for (const filename of ['tag-editor-and-optimistic-updates.js', 'player-track-source.js', 'album-track-table.js', 'album-details-components.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, filename), 'utf8'), c, { filename });
  }
  const els = { overlay: {}, cover: { innerHTML: '' }, list: { innerHTML: '' },
    duplicateWarning: { hidden: true, innerHTML: '' }, duplicateTabs: { hidden: true, innerHTML: '' } };
  const renderedTracks = [];
  Object.assign(c, {
    state: { modalReleases: [], modalDuplicateSourceIndices: { release: 1 }, ui: {} },
    document: { documentElement: { getAttribute: () => null } },
    getTrackModalElements: () => els,
    ButtonComponent: { renderActionButton: () => '', renderButton: () => '' },
    buildAlbumCoverSourceMarkersHtml: () => '',
    albumHasDisplayCover: () => false,
    formatAlbumDuration: () => 'Existing duration',
    formatTrackDuration: () => 'Existing track duration',
    buildOnPageAlertHtml: () => '<span>Existing duplicate warning</span>',
    buildTrackListHtml: tracks => {
      renderedTracks.push(tracks);
      return '<div data-existing-tracks>Existing playback tracks</div>';
    },
    renderTrackModalTabs: () => {},
    refreshTrackModalPlaybackState: () => {},
    syncMobileAlbumComposition: () => {},
  });
  return { c, els, renderedTracks };
}

test('actual Album Details never shows the duplicate copies review table; it belongs to Problematic Files', () => {
  const { c, els, renderedTracks } = loadAlbumComposition();
  const input = { ...album(), key: 'release', duplicate_sources: [], tracks: [{ track_ref: 'ordinary-ref', title: 'Ordinary' }] };
  c.renderTrackModalRelease(input);
  assert.equal(els.list.innerHTML, '<div data-existing-tracks>Existing playback tracks</div>');
  assert.equal(renderedTracks.length, 1);
  assert.equal(renderedTracks[0], input.tracks);
  assert.equal(input.tracks[0].track_ref, 'ordinary-ref');
  assert.equal(els.duplicateTabs.hidden, true);
  assert.equal(els.duplicateWarning.hidden, true);
});

test('actual Album Details preserves authorized copy selection and avoids duplicate review alongside tabs', () => {
  const { c, els, renderedTracks } = loadAlbumComposition();
  const sources = [
    { folder_path: '/one', tracks: [{ title: 'First copy', track_ref: 'first-ref' }] },
    { folder_path: '/two', tracks: [{ title: 'Second copy', track_ref: 'second-ref' }] },
  ];
  const input = { ...album(), key: 'release', duplicate_sources: sources, tracks: [] };
  const before = JSON.stringify(sources);
  c.renderTrackModalRelease(input);
  assert.equal(renderedTracks[0], sources[1].tracks);
  assert.equal(renderedTracks[0][0].track_ref, 'second-ref');
  assert.equal(els.list.innerHTML, '<div data-existing-tracks>Existing playback tracks</div>');
  assert.equal(els.duplicateTabs.hidden, false);
  assert.match(els.duplicateTabs.innerHTML, /Copy 1/);
  assert.match(els.duplicateTabs.innerHTML, /Copy 2/);
  assert.match(els.duplicateTabs.innerHTML, /class="track-modal-duplicate-tab is-active"[^>]*data-track-duplicate-source-index="1"/);
  assert.equal(JSON.stringify(sources), before);
  assert.equal(c.state.modalDuplicateSourceIndices.release, 1);
});

// Deliberately small DOM model for renderer lifecycle, not browser/layout proof.
// Setting innerHTML creates new nodes, as the browser does. Moving an existing
// subtree via replaceWith/replaceChild retains its details nodes and open state.
function disclosureDetailHost(document) {
  let markup = '';
  const host = {
    review: null,
    removeAttribute() {},
    querySelector(selector) {
      if (selector === '.duplicate-copy-review') return this.review;
      return this.review?.querySelector(selector) || null;
    },
    querySelectorAll(selector) { return this.review?.querySelectorAll(selector) || []; },
    contains(node) { return node === this.review || Boolean(this.review?.details.some(detail => detail === node || detail.summary === node)); },
    replaceChild(replacement, old) {
      assert.equal(old, this.review, 'Replacing a node that is not mounted');
      old.parentNode = null;
      replacement.parentNode = this;
      this.review = replacement;
      return old;
    },
    get innerHTML() { return markup; },
    set innerHTML(value) {
      markup = String(value);
      if (this.contains(document.activeElement)) {
        document.activeElement.wasDetached = true;
        document.activeElement = document.body;
      }
      if (this.review) this.review.parentNode = null;
      this.review = null;
      const match = markup.match(/<section\b[^>]*class="[^"]*\bduplicate-copy-review\b[^"]*"[^>]*>[\s\S]*?<\/section>/);
      if (!match) return;
      const section = {
        parentNode: this,
        details: [...match[0].matchAll(/<details\b([^>]*)>([\s\S]*?)<\/details>/g)].map((entry) => ({
          open: /(?:^|\s)open(?:\s|=|$)/.test(entry[1]),
          textContent: entry[2],
          getAttribute(name) {
            return entry[1].match(new RegExp(`${name}="([^"]*)"`))?.[1] || null;
          },
        })),
        get isConnected() { return this.parentNode?.review === this; },
        replaceWith(replacement) { this.parentNode.replaceChild(replacement, this); },
        querySelectorAll(selector) {
          return selector === 'details' || selector === '.duplicate-copy-review__copy' ? this.details : [];
        },
        contains(node) { return this.details.some(detail => detail === node || detail.summary === node); },
        querySelector(selector) { return selector === 'summary' ? this.details[0]?.summary : this.querySelectorAll(selector)[0] || null; },
      };
      for (const disclosure of section.details) {
        disclosure.summary = {
          focusOptions: null,
          focus(options) { document.activeElement = this; this.focusOptions = options; },
          get isConnected() { return section.isConnected; },
        };
      }
      this.review = section;
    },
  };
  return host;
}

function loadProblematicDisclosureLifecycle() {
  const c = load();
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-renderers-and-actions.js'), 'utf8'), c,
    { filename: 'utility-renderers-and-actions.js' });
  const input = { ...album(), key: 'release', detail_loaded: true };
  const document = { body: {}, activeElement: null };
  document.activeElement = document.body;
  const detail = disclosureDetailHost(document);
  const els = { overlay: {}, detail, count: {}, list: {
    innerHTML: '', scrollTop: 0, querySelector: () => null, querySelectorAll: () => [],
  } };
  Object.assign(c, {
    document,
    state: { utility: { problematicFiles: [input], selectedProblematicKey: 'release', loaded: true } },
    getUtilityModalElements: () => els,
    getFilteredProblematicAlbums: () => c.state.utility.problematicFiles,
    getSelectedProblematicAlbumFrom: items => items.find(item => item.key === c.state.utility.selectedProblematicKey),
    renderProblemFilterControls: () => {},
    initializeRepairSelections: () => {},
    buildProblematicAlbumListItem: () => '<div>Album navigation</div>',
    getProblematicAlbumDisplayValue: (_album, field) => field === 'album' ? 'Release' : 'Artist',
    getProblematicAlbumFileTypes: () => ['FLAC'],
    buildAlbumDisplayCoverUrl: () => '',
    getAvailableAlbumMoveActions: () => [],
    buildUtilityAlbumArtbox: () => '<span>Existing cover</span>',
    buildDetectedProblemsHtml: (_album, _musicBrainz, sections = '') => `<p>Existing problem list</p>${sections}`,
    ButtonComponent: { renderActionButton: () => '<button>Existing action</button>' },
    // A max-width:900px utility-layout rerender can occur while the page still
    // uses desktop navigation. Invoke that renderer path, without geometry claims.
    usesMobilePageLayout: () => false,
  });
  return { c, detail, input };
}

test('PF layout rerender retains mounted disclosure for identical loaded DTO and album key', () => {
  const { c, detail, input } = loadProblematicDisclosureLifecycle();
  c.renderProblematicFiles();
  const mounted = detail.querySelector('.duplicate-copy-review');
  assert.ok(mounted);
  const disclosure = mounted.querySelectorAll('details')[0];
  disclosure.open = true;
  // The surrounding album object may be refreshed while its loaded DTO remains
  // identical. Retention must depend on payload/key, not a mutable array index.
  c.state.utility.problematicFiles = [{ ...input }];
  c.renderProblematicFiles();
  assert.equal(detail.querySelector('.duplicate-copy-review'), mounted);
  assert.equal(detail.querySelectorAll('details')[0], disclosure);
  assert.equal(disclosure.open, true);
});

test('PF Combine on an album in several folders, with no duplicate copies, shows the choice of the folder to keep', () => {
  const { c, detail } = loadProblematicDisclosureLifecycle();
  const folder = (number, ref) => ({ copy_number: number, copy_ref: ref, folder_path: `/m/Folder ${number}`,
    folder_name: `Folder ${number}`, track_count: 1, total_duration_seconds: 60,
    tracks: [{ title: 'One', file_name: '1.flac', track_number: 1 }] });
  c.state.utility.problematicFiles = [{ key: 'release', detail_loaded: true,
    allowed_actions: { 'library.files.move': true, 'library.files.edit_tags': true },
    // As the album's details arrive: no copies is an empty list, not a missing one.
    duplicate_copy_review: [], folder_review: [folder(1, 'dcr1.kept'), folder(2, 'dcr1.other')] }];
  c.ButtonComponent.renderButton = ({ label, attributes = {} }) => (
    `<button ${Object.entries(attributes).map(([key, value]) => `${key}="${escapeHtml(value)}"`).join(' ')}>${label}</button>`);
  c.renderProblematicFiles();
  const listed = detail.querySelector('.duplicate-copy-review');
  assert.ok(listed);
  assert.match(detail.innerHTML, /data-album-combine-start="1"/);
  // The click on Combine: the same album, its folders now one choosable row each.
  c.state.utility.albumCombine = { albumKey: 'release', keepRef: '' };
  c.renderProblematicFiles();
  assert.match(detail.innerHTML, /data-album-combine-keep="dcr1\.kept"[^]*data-album-combine-keep="dcr1\.other"/);
  assert.notEqual(detail.querySelector('.duplicate-copy-review'), listed,
    'the section listing the folders is replaced by the choice, not kept mounted over it');
});

test('PF newer DTO for the same selected album preserves the expanded disclosure', () => {
  const { c, detail, input } = loadProblematicDisclosureLifecycle();
  input.duplicate_copy_review[0].copy_ref = 'dcr1.7.first';
  input.duplicate_copy_review[1].copy_ref = 'dcr1.7.second';
  c.renderProblematicFiles();
  const mounted = detail.querySelector('.duplicate-copy-review');
  mounted.querySelectorAll('details')[0].open = true;
  const replacement = JSON.parse(JSON.stringify(input.duplicate_copy_review));
  replacement[0].tracks[0].title = 'Updated title';
  replacement.reverse();
  c.state.utility.problematicFiles = [{ ...input, duplicate_copy_review: replacement }];
  c.renderProblematicFiles();
  const next = detail.querySelector('.duplicate-copy-review');
  assert.notEqual(next, mounted);
  assert.equal(mounted.isConnected, false);
  assert.equal(next.querySelectorAll('details')[0].open, false);
  assert.equal(next.querySelectorAll('details')[1].open, true);
  assert.match(next.querySelectorAll('details')[1].textContent, /Updated title/);
});

test('PF switching album key clears disclosure even when a DTO reference is reused', () => {
  const { c, detail, input } = loadProblematicDisclosureLifecycle();
  c.renderProblematicFiles();
  const mounted = detail.querySelector('.duplicate-copy-review');
  mounted.querySelectorAll('details')[0].open = true;
  c.state.utility.problematicFiles = [{ ...input, key: 'another-release' }];
  c.state.utility.selectedProblematicKey = 'another-release';
  c.renderProblematicFiles();
  const next = detail.querySelector('.duplicate-copy-review');
  assert.notEqual(next, mounted);
  assert.ok(next.querySelectorAll('details').every(node => !node.open));
});

test('PF layout rerender preserves focus on the retained disclosure summary', () => {
  const { c, detail } = loadProblematicDisclosureLifecycle();
  c.renderProblematicFiles();
  const mounted = detail.querySelector('.duplicate-copy-review');
  const summary = mounted.querySelector('summary');
  summary.focus();
  c.renderProblematicFiles();
  assert.equal(detail.querySelector('.duplicate-copy-review'), mounted);
  assert.equal(c.document.activeElement, summary);
  assert.equal(summary.isConnected, true);
  if (summary.wasDetached) {
    assert.equal(summary.focusOptions?.preventScroll, true, 'Restoring a detached summary must not scroll the detail');
  }
});

test('authorized Delete previews, confirms exact whole folder, removes, and refreshes both surfaces', async () => {
  const requests = [];
  const confirmations = [];
  const refreshes = [];
  const toasts = [];
  let duringRemoval = null;
  const c = {
    console,
    URL,
    state: { view: {}, utility: {} },
    buildApiUrl: () => '/view-data',
    fetchAndRender: async (...args) => { refreshes.push(['view', ...args]); },
    loadProblematicFiles: async (...args) => { refreshes.push(['problematic', ...args]); },
    showToast: (...args) => { toasts.push(args); },
    showAppConfirmDialog: async options => { confirmations.push(options); return true; },
    fetch: async (url, options = {}) => {
      requests.push([url, options]);
      // The preview comes from the library's rows, its folder's file counts included (migration 0362).
      if (requests.length === 1) return { ok: true, json: async () => ({ ok: true, preview: {
        folder_name: '2007 - Second copy', indexed_audio_file_count: 12, folder_audio_file_count: 12,
        folder_other_file_count: 4, surviving_copy_count: 1, confirmation_ref: 'dcc1.7.confirm',
      } }) };
      duringRemoval = { keys: c.state.utility.problematicFiles.map(item => item.key),
        selected: c.state.utility.selectedProblematicKey, pending: c.state.utility.duplicateCopyRemovalPending };
      return { ok: true, status: 200, json: async () => ({ ok: true, result: { retired_file_count: 2 } }) };
    },
  };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });
  c.loadProblematicFiles = async (...args) => { refreshes.push(['problematic', ...args]); c.state.utility.problematicFiles = []; };
  c.state.utility.selectedProblematicKey = 'album:key';
  c.state.utility.problematicFiles = [{ key: 'album:key' }, { key: 'other:key' }];
  let detailRenders = 0;
  c.renderUtilityModalContent = () => { detailRenders += 1; };
  const selected = { copy_number: 2, copy_ref: 'dcr1.7.copy', folder_name: 'Second copy' };

  assert.equal(await c.performDuplicateCopyRemoval({ key: 'album:key' }, selected), true);

  assert.match(requests[0][0], /duplicate-copy-preview\?album_key=album%3Akey&copy_ref=dcr1\.7\.copy/);
  // Owner 2026-12-08: the dialog states, at once, everything the folder deletion removes.
  assert.equal(confirmations[0].message,
    'Delete the folder "2007 - Second copy" with its 12 audio files and 4 other files? '
    + 'This cannot be undone; 1 other copy remains.');
  assert.equal(confirmations[0].danger, true);
  assert.equal(requests[1][0], '/utilities/problematic-files/duplicate-copy-remove');
  assert.deepEqual(JSON.parse(requests[1][1].body), {
    album_key: 'album:key', copy_ref: 'dcr1.7.copy', confirmation_ref: 'dcc1.7.confirm', confirmed: true,
  });
  assert.deepEqual(refreshes.map(item => item[0]), ['problematic', 'view']);
  assert.equal(toasts.at(-1)[1], 'success');
  // Owner 2026-11-16: the album leaves the list at once, nothing is selected and the loader shows until it finishes.
  assert.deepEqual(JSON.parse(JSON.stringify(duringRemoval)), { keys: ['other:key'], selected: '', pending: { albumKey: 'album:key' } });
  assert.equal(c.state.utility.duplicateCopyRemovalPending, null);
  assert.equal(c.state.utility.selectedProblematicKey, '');
  assert.equal(detailRenders, 2);
});

function loadExtraFilesRemoval(answer) {
  const requests = [];
  const forms = [];
  const confirmations = [];
  const c = {
    console, URL, state: { view: {}, utility: { problematicFiles: [{ key: 'album:key' }] } },
    showToast: () => {},
    buildApiUrl: () => '/view-data',
    fetchAndRender: async () => {},
    loadProblematicFiles: async () => {},
    buildUtilityCompactTable: options => `<table>${options.rows.map(row => `<tr><td>${row.cells.file}</td></tr>`).join('')}</table>`,
    escapeHtml: value => String(value),
    showAppFormDialog: async options => { forms.push(options); return answer; },
    showAppConfirmDialog: async options => { confirmations.push(options); return true; },
    fetch: async (url, options = {}) => {
      requests.push([url, options]);
      if (requests.length === 1) return { ok: true, json: async () => ({ ok: true, preview: {
        folder_name: '2007 - Second copy', indexed_audio_file_count: 3, folder_audio_file_count: 3,
        folder_other_file_count: 0, surviving_copy_count: 1, confirmation_ref: 'dcc1.7.confirm',
        extra_files: ['03 - Bonus Song.flac'], extra_target_folder: '2007 - First copy',
      } }) };
      return { ok: true, status: 200, json: async () => ({ ok: true, result: { retired_file_count: 3 } }) };
    },
  };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });
  return { c, requests, forms, confirmations };
}

test('a copy holding a song the other lacks asks to copy it to the remaining folder, and Yes sends it', async () => {
  const { c, requests, forms, confirmations } = loadExtraFilesRemoval(true);

  assert.equal(await c.performDuplicateCopyRemoval({ key: 'album:key' }, { copy_number: 2, copy_ref: 'dcr1.7.copy' }), true);

  // The shared dialog, the file listed, Yes or No.
  assert.equal(forms.length, 1);
  assert.equal(forms[0].title, 'Copy the extra file to the remaining folder?');
  assert.equal(forms[0].description, 'The remaining copy is in "2007 - First copy".');
  assert.match(forms[0].contentHtml, /03 - Bonus Song\.flac/);
  assert.equal(forms[0].submitLabel, 'Yes');
  assert.equal(forms[0].cancelLabel, 'No');
  assert.equal(confirmations[0].message,
    'Delete the folder "2007 - Second copy" with its 3 audio files? This cannot be undone; 1 other copy remains. '
    + '1 extra music file is copied to "2007 - First copy" first.');
  assert.deepEqual(JSON.parse(requests[1][1].body), {
    album_key: 'album:key', copy_ref: 'dcr1.7.copy', confirmation_ref: 'dcc1.7.confirm', confirmed: true,
    copy_extra_files: true,
  });
});

test('No to copying the extra file still asks to delete, and deletes without copying', async () => {
  const { c, requests, confirmations } = loadExtraFilesRemoval(null);

  await c.performDuplicateCopyRemoval({ key: 'album:key' }, { copy_number: 2, copy_ref: 'dcr1.7.copy' });

  assert.equal(confirmations[0].message,
    'Delete the folder "2007 - Second copy" with its 3 audio files? This cannot be undone; 1 other copy remains.');
  assert.equal(JSON.parse(requests[1][1].body).copy_extra_files, false);
});

test('the Delete dialog never says "0 other files" for a folder that holds only audio', async () => {
  const confirmations = [];
  const c = {
    console, URL, state: { view: {}, utility: { problematicFiles: [] } },
    showToast: () => {},
    showAppConfirmDialog: async options => { confirmations.push(options); return false; },
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, preview: {
      folder_name: 'Audio only', indexed_audio_file_count: 3, folder_audio_file_count: 3,
      folder_other_file_count: 0, surviving_copy_count: 1, confirmation_ref: 'dcc1.7.confirm',
    } }) }),
  };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });
  await c.performDuplicateCopyRemoval({ key: 'album:key' }, { copy_number: 2, copy_ref: 'dcr1.7.copy' });
  // Owner 2026-12-09: "and 0 other files" is not printed when there are no other files.
  assert.equal(confirmations[0].message,
    'Delete the folder "Audio only" with its 3 audio files? This cannot be undone; 1 other copy remains.');
});

test('the Delete dialog names a folder its one-time count has not reached without numbering its other files', async () => {
  const confirmations = [];
  const c = { console, URL, state: { view: {}, utility: {} }, buildApiUrl: () => '/view-data', fetchAndRender: async () => {},
    showToast: () => {}, showAppConfirmDialog: async options => { confirmations.push(options); return false; },
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, preview: {
      folder_name: 'Live', indexed_audio_file_count: 1, surviving_copy_count: 2, confirmation_ref: 'c',
      folder_counting: { roots_done: 0, roots_total: 2, folders_counted: 340 },
    } }) }) };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });

  assert.equal(await c.performDuplicateCopyRemoval({ key: 'album:key' }, { copy_ref: 'r' }), false);

  assert.equal(confirmations[0].message,
    'Delete the folder "Live" with its 1 audio file and every other file in it? '
    + 'This cannot be undone; 2 other copies remain. Other files are still being counted (340 folders so far).');
});

test('a failed duplicate removal restores the list, selection and loaded detail from memory without reloading', async () => {
  // DUP-COPY-DELETE-01 (owner, 2026-12-09): a failed delete reloaded Problematic Files, dropped the selection
  // and left the detail Loading for seconds, only to show what was already open.
  const toasts = [];
  const requests = [];
  const reloads = [];
  const c = { console, URL, state: { view: {}, utility: {} }, buildApiUrl: () => '/view-data',
    fetchAndRender: async (...args) => { reloads.push(['view', ...args]); },
    showToast: (...args) => { toasts.push(args); }, showAppConfirmDialog: async () => true,
    fetch: async (url) => {
      requests.push(url);
      return /preview/.test(url)
        ? { ok: true, json: async () => ({ ok: true, preview: { confirmation_ref: 'c' } }) }
        : { ok: false, status: 409, json: async () => ({ ok: false, error: 'Folder is in use.' }) };
    } };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });
  c.loadProblematicFiles = async (...args) => { reloads.push(['problematic', ...args]); };
  c.loadProblematicAlbumDetail = async (...args) => { reloads.push(['detail', ...args]); };
  const rendered = [];
  c.renderUtilityModalContent = () => {
    rendered.push({ keys: c.state.utility.problematicFiles.map(item => item.key),
      selected: c.state.utility.selectedProblematicKey, pending: c.state.utility.duplicateCopyRemovalPending });
  };
  const first = { key: 'first:key', detail_loaded: false };
  const selected = { key: 'album:key', detail_loaded: true, problem_reasons: ['Duplicate files'],
    duplicate_copy_review: [{ copy_ref: 'r' }, { copy_ref: 's' }] };
  const last = { key: 'last:key', detail_loaded: false };
  const prior = [first, selected, last];
  c.state.utility.problematicFiles = prior;
  c.state.utility.selectedProblematicKey = 'album:key';

  assert.equal(await c.performDuplicateCopyRemoval(selected, { copy_ref: 'r' }), false);

  assert.deepEqual(requests.map(url => url.split('?')[0]), [
    '/utilities/problematic-files/duplicate-copy-preview', '/utilities/problematic-files/duplicate-copy-remove']);
  assert.deepEqual(reloads, [], 'a failed delete reloads neither the list, the detail nor the gallery');
  assert.equal(c.state.utility.duplicateCopyRemovalPending, null);
  assert.equal(c.state.utility.selectedProblematicKey, 'album:key');
  assert.deepEqual(Array.from(c.state.utility.problematicFiles, item => item.key), ['first:key', 'album:key', 'last:key']);
  // The very entry held before, its loaded detail with it: nothing shows Loading.
  assert.equal(c.state.utility.problematicFiles[1], selected);
  assert.equal(c.state.utility.problematicFiles[1].detail_loaded, true);
  assert.deepEqual(JSON.parse(JSON.stringify(rendered.at(-1))),
    { keys: ['first:key', 'album:key', 'last:key'], selected: 'album:key', pending: null });
  assert.deepEqual(toasts.at(-1).slice(0, 2), ['Folder is in use.', 'error']);
});

test('copies rated differently ask which rating to keep: the choice goes with the delete, Cancel deletes nothing', async () => {
  for (const cancel of [false, true]) {
    const toasts = [];
    const bodies = [];
    const c = { console, URL, state: { view: {}, utility: {} }, buildApiUrl: () => '/view-data', fetchAndRender: async () => {},
      showToast: (...args) => { toasts.push(args); }, showAppConfirmDialog: async () => true, renderUtilityModalContent: () => {},
      fetch: async (url, options) => {
        if (/preview/.test(url)) return { ok: true, json: async () => ({ ok: true, preview: { confirmation_ref: 'c' } }) };
        bodies.push(JSON.parse(options.body));
        return bodies.length === 1
          ? { ok: false, status: 409, json: async () => ({ ok: false, error: 'rating_choice_required', ratings_ref: 'rc1.1.d',
            copies: [{ ref: 'copy-0', rating: 8 }, { ref: 'copy-1', rating: 6 }] }) }
          : { ok: true, json: async () => ({ ok: true, result: {} }) };
      } };
    c.window = c;
    vm.createContext(c);
    vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
    vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
      { filename: 'utility-loaders-and-cover-lookup.js' });
    c.loadProblematicFiles = async () => {};
    c.buildUtilityAlbumArtbox = () => '';
    c.chooseRatingToKeep = async payload => (cancel ? null : { copy_ref: 'copy-0', ratings_ref: payload.ratings_ref });
    const entry = { key: 'album:key', detail_loaded: true };
    c.state.utility.problematicFiles = [entry];
    c.state.utility.selectedProblematicKey = 'album:key';

    assert.equal(await c.performDuplicateCopyRemoval(entry, { copy_ref: 'r' }), !cancel);
    assert.deepEqual(bodies.map(body => body.rating_choice), cancel
      ? [undefined] : [undefined, { copy_ref: 'copy-0', ratings_ref: 'rc1.1.d' }]);
    if (cancel) {
      assert.deepEqual(toasts, [], 'Cancel is no failure');
      assert.equal(c.state.utility.problematicFiles[0], entry, 'the entry is back with its loaded detail');
      assert.equal(c.state.utility.selectedProblematicKey, 'album:key');
      assert.equal(c.state.utility.duplicateCopyRemovalPending, null);
    } else {
      assert.deepEqual(toasts.at(-1).slice(0, 2), ['Duplicate copy deleted.', 'success']);
    }
  }
});

test('a failed duplicate removal keeps an entry the owner selected meanwhile and the list it browsed', async () => {
  const c = { console, URL, state: { view: {}, utility: {} }, buildApiUrl: () => '/view-data', fetchAndRender: async () => {},
    showToast: () => {}, showAppConfirmDialog: async () => true };
  c.fetch = async (url) => {
    if (/preview/.test(url)) return { ok: true, json: async () => ({ ok: true, preview: { confirmation_ref: 'c' } }) };
    // While the delete runs the owner opens another entry and a further page arrives.
    c.state.utility.selectedProblematicKey = 'first:key';
    c.state.utility.problematicFiles = [...c.state.utility.problematicFiles, { key: 'next:key' }];
    return { ok: false, status: 500, json: async () => ({}) };
  };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });
  c.loadProblematicFiles = async () => { throw new Error('no reload expected'); };
  c.renderUtilityModalContent = () => {};
  const selected = { key: 'album:key', detail_loaded: true };
  c.state.utility.problematicFiles = [{ key: 'first:key' }, selected, { key: 'last:key' }];
  c.state.utility.selectedProblematicKey = 'album:key';

  assert.equal(await c.performDuplicateCopyRemoval(selected, { copy_ref: 'r' }), false);

  assert.equal(c.state.utility.selectedProblematicKey, 'first:key');
  assert.deepEqual(Array.from(c.state.utility.problematicFiles, item => item.key),
    ['first:key', 'album:key', 'last:key', 'next:key']);
  assert.equal(c.state.utility.problematicFiles[1], selected);
});

test('utility delegation consumes duplicate Delete without toggling its disclosure', () => {
  const source = fs.readFileSync(path.join(runtime, 'bootstrap-utility-event-handlers.js'), 'utf8');
  assert.match(source, /closest\('\[data-delete-duplicate-copy\]'\)/);
  assert.match(source, /deleteDuplicateCopyButton[\s\S]*?preventDefault\(\)[\s\S]*?stopPropagation\(\)/);
  assert.match(source, /performDuplicateCopyRemoval\(album, copy\)/);
});

test('each copy names its album, and a Duplicate files row names its song in the other copies as text links', () => {
  const c = load();
  const input = { duplicate_copy_review: [
    { copy_number: 1, album_title: 'Full <Album>', folder_name: 'Full', track_count: 2, tracks: [
      { title: 'Morning Bell', file_name: '01.flac', path: '/m/Full/01.flac', track_number: 1 },
      { title: 'Harbor Lights', file_name: '02.flac', path: '/m/Full/02.flac', track_number: 2 }] },
    { copy_number: 2, album_title: 'Part Copy', folder_name: 'Part', track_count: 1, tracks: [
      { title: 'Harbor Lights', file_name: '02.flac', path: '/m/Part/02.flac', track_number: 2 }] },
    { copy_number: 3, folder_name: 'Elsewhere', track_count: 1, tracks: [
      { title: 'Harbor Lights', file_name: '05.flac', path: '/m/Elsewhere/05.flac', track_number: 5 }] },
  ] };

  const review = c.buildDuplicateCopyReviewHtml(input);
  assert.match(review, /<strong>Copy 1<\/strong> · Full &lt;Album&gt; · 2 tracks/);
  assert.match(review, /<strong>Copy 2<\/strong> · Part Copy · 1 track/);

  const links = c.buildDuplicateOtherCopiesHtml(input, { path: '/m/Part/02.flac', filename: '02.flac' });
  assert.match(links, /^<span class="duplicate-copy-links" data-duplicate-other-copies>Same song in /);
  assert.match(links, /<button class="ui-text-link" type="button" data-open-duplicate-copy="problematic-duplicate-review-1">Copy 1<\/button><span class="utility-detail-meta">Full &lt;Album&gt; · 2\. Harbor Lights<\/span>/);
  // The same song at another track number is not the same song.
  assert.doesNotMatch(links, /Copy 3|Copy 2/);
  assert.equal(c.buildDuplicateOtherCopiesHtml(input, { path: '/m/Elsewhere/05.flac', filename: '05.flac' }), '');
  assert.equal(c.buildDuplicateOtherCopiesHtml(input, { path: '/m/Unknown.flac', filename: 'Unknown.flac' }), '');
});

test('an open entry shows its Duplicate copies before its Detected problems', () => {
  const source = fs.readFileSync(path.join(runtime, 'utility-list-builders.js'), 'utf8');
  // The copies follow the entry's problem-label row and come before Detected problems (buildDetectedProblemsHtml's sections).
  assert.match(source, /buildDetectedProblemsHtml\(album, buildMusicBrainzAlbumSectionsHtml\(album\),\s*buildDuplicateCopyReviewHtml\(album\)/);
  assert.match(source, /<div class="utility-album-problem-labels">\$\{albumProblems\}<\/div>\s*\$\{sectionsHtml\}\s*\$\{table \|\| musicBrainzHtml \? '<h4 class="utility-detail-section-title">Detected problems/);
});
