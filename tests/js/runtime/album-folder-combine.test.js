// Combine (G-14): an album in several album folders lists each folder like a copy; Combine above the tables
// folds them to one choosable row per folder with the blue selection check; the chosen folder keeps the album.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');

function load(utility = {}) {
  const context = { escapeHtml, console, state: { utility } };
  context.window = context;
  context.ButtonComponent = { ...require('../../../music_app/static/js/button-component.js'),
    renderButton: ({ label, disabled = false, attributes = {} }) => (
      `<button${disabled ? ' disabled' : ''} ${Object.entries(attributes).map(([key, value]) => `${key}="${escapeHtml(value)}"`).join(' ')}>${label}</button>`) };
  vm.createContext(context);
  for (const file of ['compact-data-table.js', 'utility-list-builders.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context, { filename: file });
  }
  return context;
}

function album(actions = { 'library.files.move': true, 'library.files.edit_tags': true }) {
  const folder = (number, ref, folderPath, titles) => ({ copy_number: number, copy_ref: ref, folder_path: folderPath,
    folder_name: folderPath.split('/').pop(), track_count: titles.length, total_duration_seconds: 60,
    tracks: titles.map((title, index) => ({ title, file_name: `${index + 1}.flac`, track_number: index + 1 })) });
  return { key: 'band::album', allowed_actions: actions, folder_review: [
    folder(1, 'dcr1.kept', '/m/Band/Album <A>', ['One', 'Three']),
    folder(2, 'dcr1.other', '/h/Album (rest)', ['Two']),
  ] };
}

test('the folders are listed like copies under Album folders, with Combine above the tables and no delete', () => {
  const html = load().buildAlbumFolderReviewHtml(album());
  assert.match(html, /<h4 class="utility-detail-section-title">Album folders<\/h4><div class="utility-detected-actions"><button data-album-combine-start="1">Combine<\/button><\/div><details/);
  assert.equal((html.match(/<details\b/g) || []).length, 2);
  assert.match(html, /<strong>Folder 1<\/strong>/);
  assert.match(html, /\/m\/Band\/Album &lt;A&gt;/);
  assert.doesNotMatch(html, /data-delete-duplicate-copy/);
});

test('Combine needs both the move and the tag editing permission, and fewer than two folders show nothing', () => {
  const c = load();
  for (const actions of [{ 'library.files.move': true }, { 'library.files.edit_tags': true },
    { 'library.inventory.manage': true, 'library.files.edit_tags': true }]) {
    assert.match(c.buildAlbumFolderReviewHtml(album(actions)), /<button disabled data-album-combine-start="1">/);
  }
  assert.equal(c.buildAlbumFolderReviewHtml({ ...album(), folder_review: album().folder_review.slice(0, 1) }), '');
  assert.equal(c.buildAlbumFolderReviewHtml({ key: 'x' }), '');
});

test('in Combine the tables fold to one choosable row per folder, the chosen one carrying the blue check', () => {
  const picking = load({ albumCombine: { albumKey: 'band::album', keepRef: '' } }).buildAlbumFolderReviewHtml(album());
  assert.doesNotMatch(picking, /<details\b/);
  assert.match(picking, /data-cdt-selection="single"/);
  assert.equal((picking.match(/class="compact-data-table-check" aria-hidden="true">&#10003;<\/span>/g) || []).length, 2);
  assert.equal((picking.match(/type="radio" name="album-combine-keep"/g) || []).length, 2);
  assert.doesNotMatch(picking, / checked/);
  assert.match(picking, /<button disabled data-album-combine-confirm="1">Combine into this folder<\/button>/);
  assert.match(picking, /data-album-combine-cancel="1">Cancel<\/button>/);

  const chosen = load({ albumCombine: { albumKey: 'band::album', keepRef: 'dcr1.other' } }).buildAlbumFolderReviewHtml(album());
  assert.match(chosen, /aria-selected="true"[^]*value="dcr1\.other" checked aria-label="Keep Folder 2" data-album-combine-keep="dcr1\.other"/);
  assert.match(chosen, /<button data-album-combine-confirm="1">Combine into this folder<\/button>/);
  // Another album's Combine never folds this one.
  assert.match(load({ albumCombine: { albumKey: 'other', keepRef: '' } }).buildAlbumFolderReviewHtml(album()), /<details/);
});

test('the entry\'s problem labels sit under its info block, above its copies and album folders', () => {
  const c = load();
  c.getIgnorableProblemRows = () => [];
  c.normalizeProblemFilterReason = reason => String(reason || '').toLowerCase();
  c.getVisibleProblemSuggestions = () => [];
  c.getIgnoredRepairRowKeys = () => [];
  c.buildAlertLabelHtml = ({ message }) => `<span class="alert-label">${message}</span>`;
  const input = { ...album(), problem_reasons: ['Album in multiple folders'] };
  const html = c.buildDetectedProblemsHtml(input, '', c.buildAlbumFolderReviewHtml(input));
  const label = html.indexOf('>Album in multiple folders<');
  assert.ok(label > html.indexOf('<div class="utility-album-problem-labels">'), 'the label is in the shared label row');
  assert.ok(label < html.indexOf('Album folders</h4>'), 'the label row comes before the folder tables');
  assert.equal(html.slice(html.indexOf('Album folders</h4>')).includes('>Album in multiple folders<'), false);
  const source = fs.readFileSync(path.join(runtime, 'utility-list-builders.js'), 'utf8');
  assert.match(source, /buildDetectedProblemsHtml\(album, buildMusicBrainzAlbumSectionsHtml\(album, \{ beside: true \}\),\s*buildDuplicateCopyReviewHtml\(album\) \+ buildAlbumFolderReviewHtml\(album\)\)/,
    'the open entry passes its copies, then its album folders, to follow the label row');
});

test('the utility delegation starts, picks, cancels and confirms Combine', () => {
  const source = fs.readFileSync(path.join(runtime, 'bootstrap-utility-event-handlers.js'), 'utf8');
  assert.match(source, /\[data-album-combine-start\], \[data-album-combine-keep\], \[data-album-combine-cancel\], \[data-album-combine-confirm\]/);
  assert.match(source, /performAlbumFolderCombine\(album, folder\)/);
});

function loadCombine(responses) {
  const requests = [];
  const confirmations = [];
  const toasts = [];
  const refreshes = [];
  const c = {
    console, state: { view: {}, utility: { albumCombine: { albumKey: 'band::album', keepRef: 'dcr1.kept' } } },
    buildApiUrl: () => '/view-data',
    fetchAndRender: async () => { refreshes.push('view'); },
    renderUtilityModalContent: () => {},
    showToast: (...args) => { toasts.push(args); },
    showAppConfirmDialog: async options => { confirmations.push(options); return true; },
    fetch: async (url, options) => { requests.push([url, options]); return responses.shift(); },
  };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });
  c.loadProblematicFiles = async (...args) => { refreshes.push(['problematic', ...args]); };
  return { c, requests, confirmations, toasts, refreshes };
}

test('Combine confirms what moves where, posts the kept folder once, and refreshes both surfaces', async () => {
  const run = loadCombine([{ ok: true, json: async () => ({ ok: true, moved: 1, kept_folder_count: 0 }) }]);
  const input = album();
  assert.equal(await run.c.performAlbumFolderCombine(input, input.folder_review[0]), true);
  assert.equal(run.confirmations[0].title, 'Combine album folders?');
  assert.equal(run.confirmations[0].message, 'Move 1 music file from 1 other folder into "/m/Band/Album <A>" and rename it like its files? Folders left empty are removed.');
  assert.deepEqual(run.requests.map(([url, options]) => [url, JSON.parse(options.body)]), [[
    '/utilities/problematic-files/album-combine', { album_key: 'band::album', keep_ref: 'dcr1.kept', confirmed: true }]]);
  assert.deepEqual(JSON.parse(JSON.stringify(run.refreshes)), [['problematic', true], 'view']);
  assert.deepEqual(run.toasts.at(-1).slice(0, 2), ['Album folders combined.', 'success']);
  assert.equal(run.c.state.utility.albumCombine, null);
});

test('a refused Combine names why, keeps the choice, and refreshes nothing', async () => {
  const run = loadCombine([{ ok: false, json: async () => ({ ok: false, error: '"02 - Two.flac" is already in the folder "Album". Nothing was moved.' }) }]);
  const input = album();
  assert.equal(await run.c.performAlbumFolderCombine(input, input.folder_review[0]), false);
  assert.deepEqual(run.toasts.at(-1).slice(0, 2), ['"02 - Two.flac" is already in the folder "Album". Nothing was moved.', 'error']);
  assert.deepEqual(run.refreshes, []);
  assert.deepEqual(JSON.parse(JSON.stringify(run.c.state.utility.albumCombine)), { albumKey: 'band::album', keepRef: 'dcr1.kept' });
  assert.equal(run.c.state.utility.albumCombinePending, null);
});

// The folders' files carry different ratings: the server asks which to keep, and Combine goes again with it.
const ratingRefusal = { ok: false, status: 409, json: async () => ({ ok: false, error: 'rating_choice_required',
  ratings_ref: 'rc1.1.r', message: 'These copies have different ratings. Choose the rating to keep.',
  copies: [{ ref: 'copy-0', rating: 8, album: 'Album', folder: 'Album <A>', tracks: 2 },
    { ref: 'copy-1', rating: 6, album: 'Album', folder: 'Album (rest)', tracks: 1 }] }) };

test('folders rated differently ask which rating to keep, then Combine goes again with the choice', async () => {
  const run = loadCombine([ratingRefusal, { ok: true, json: async () => ({ ok: true, moved: 1, kept_folder_count: 0 }) }]);
  run.c.buildUtilityAlbumArtbox = () => '';
  run.c.chooseRatingToKeep = async payload => ({ copy_ref: payload.copies[1].ref, ratings_ref: payload.ratings_ref });
  const input = album();
  assert.equal(await run.c.performAlbumFolderCombine(input, input.folder_review[0]), true);
  assert.deepEqual(run.requests.map(([, options]) => JSON.parse(options.body).rating_choice), [
    undefined, { copy_ref: 'copy-1', ratings_ref: 'rc1.1.r' }]);
  assert.deepEqual(run.toasts.at(-1).slice(0, 2), ['Album folders combined.', 'success']);
});

test('Cancel in the rating choice moves nothing, shows no error and keeps the Combine choice', async () => {
  const run = loadCombine([ratingRefusal]);
  run.c.chooseRatingToKeep = async () => null;
  const input = album();
  assert.equal(await run.c.performAlbumFolderCombine(input, input.folder_review[0]), false);
  assert.equal(run.requests.length, 1);
  assert.deepEqual(run.toasts, []);
  assert.deepEqual(run.refreshes, []);
  assert.equal(run.c.state.utility.albumCombinePending, null);
  assert.deepEqual(JSON.parse(JSON.stringify(run.c.state.utility.albumCombine)), { albumKey: 'band::album', keepRef: 'dcr1.kept' });
});

test('both Combine action rows keep the shared 20px gap from the table below them', () => {
  const css = fs.readFileSync(path.join(runtime, '../../css/runtime/utilities.css'), 'utf8');
  assert.match(css, /\.utility-detected-actions:not\(\.utility-detected-actions--sticky\):has\(\+ :is\(\.compact-data-table, details\)\) \{\s*margin-bottom: 20px;\s*\}/);
  // The rule reaches a row only when the table follows it directly.
  const normal = load().buildAlbumFolderReviewHtml(album());
  assert.match(normal, /<div class="utility-detected-actions">.*?<\/div><details\b/);
  const choosing = load({ albumCombine: { albumKey: 'band::album', keepRef: '' } }).buildAlbumFolderReviewHtml(album());
  assert.match(choosing, /<div class="utility-detected-actions">(?:<button[^]*?<\/button>)+<\/div><div class="compact-data-table"/);
});
