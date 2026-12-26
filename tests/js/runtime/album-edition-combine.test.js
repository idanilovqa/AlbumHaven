'use strict';

// Combine for the albums of one edition ("MBID: Edition split across albums"): the folders list under
// "Albums of this edition" with each folder's disc, the dialog lists what the server's preview plans, and the
// confirm sends edition: true. The phone app shows no Combine.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');

function load(utility = {}, extra = {}) {
  const context = { escapeHtml, console, state: { utility }, ...extra };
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

function edition() {
  const folder = (number, ref, folderPath, disc) => ({ copy_number: number, copy_ref: ref, folder_path: folderPath,
    folder_name: folderPath.split('/').pop(), track_count: 2, total_duration_seconds: 60, disc_number: disc,
    tracks: [{ title: 'One', file_name: '1.flac', track_number: 1 }, { title: 'Two', file_name: '2.flac', track_number: 2 }] });
  return { key: 'harbor field::tidal atlas (cd 1)', folder_review_edition: true,
    allowed_actions: { 'library.files.move': true, 'library.files.edit_tags': true },
    folder_review: [folder(1, 'dcr1.one', '/m/Harbor Field/Tidal Atlas (CD 1)', 1),
      folder(2, 'dcr1.two', '/m/Harbor Field/Tidal Atlas (CD 2)', 2)] };
}

test('an edition lists its folders under Albums of this edition, each with its disc', () => {
  const html = load().buildAlbumFolderReviewHtml(edition());
  assert.match(html, /<h4 class="utility-detail-section-title">Albums of this edition<\/h4><div class="utility-detected-actions"><button data-album-combine-start="1">Combine<\/button>/);
  assert.match(html, /<strong>Folder 1 · Disc 1<\/strong>/);
  assert.match(html, /<strong>Folder 2 · Disc 2<\/strong>/);
  const choosing = load({ albumCombine: { albumKey: edition().key, keepRef: '' } }).buildAlbumFolderReviewHtml(edition());
  assert.match(choosing, /<h4 class="utility-detail-section-title">Albums of this edition<\/h4>/);
  assert.match(choosing, /aria-label="Keep Folder 2 · Disc 2"/);
});

test('the phone app shows the folders without Combine, for an edition and for one album', () => {
  const phone = load({}, { isAndroidShell: () => true });
  for (const input of [edition(), { ...edition(), folder_review_edition: false }]) {
    const html = phone.buildAlbumFolderReviewHtml(input);
    assert.match(html, /<details\b/);
    assert.doesNotMatch(html, /data-album-combine-start|utility-detected-actions/);
  }
});

function loadCombine(responses) {
  const requests = [];
  const confirmations = [];
  const toasts = [];
  const refreshes = [];
  const c = {
    console, state: { view: {}, utility: { albumCombine: { albumKey: edition().key, keepRef: 'dcr1.one' } } },
    buildApiUrl: () => '/view-data',
    fetchAndRender: async () => { refreshes.push('view'); },
    renderUtilityModalContent: () => {},
    showToast: (...args) => { toasts.push(args); },
    showAppConfirmDialog: async options => { confirmations.push(options); return true; },
    waitForBrowserTimeout: async () => {},
    fetch: async (url, options) => {
      requests.push([url, options?.body ? JSON.parse(options.body) : null]);
      return responses.shift();
    },
  };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'rating-choice-dialog.js'), 'utf8'), c);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'utility-loaders-and-cover-lookup.js'), 'utf8'), c,
    { filename: 'utility-loaders-and-cover-lookup.js' });
  c.loadProblematicFiles = async (...args) => { refreshes.push(['problematic', ...args]); };
  return { c, requests, confirmations, toasts, refreshes };
}

const PREVIEW = { ok: true, json: async () => ({ ok: true, preview: {
  title: 'Tidal Atlas', total_discs: 2, moved: 2, kept_folder: '/m/Harbor Field/Tidal Atlas (CD 1)',
  discs: [{ disc_number: 1, track_numbers: [1, 2] }, { disc_number: 2, track_numbers: [1, 2, 4] }] } }) };

const CONFIRMED = { ok: true, json: async () => ({ ok: true, moved: 2, kept_folder_count: 0, tags_job: 'job 1' }) };
const job = body => ({ ok: true, json: async () => ({ ok: true, id: 'job 1', albums: 2, ...body }) });

test('an edition previews, names the moves, tags and track numbers, then confirms with edition: true', async () => {
  const run = loadCombine([PREVIEW, CONFIRMED, job({ running: true, saved: 1, error: null }),
    job({ running: false, saved: 2, error: null })]);
  const input = edition();
  assert.equal(await run.c.performAlbumFolderCombine(input, input.folder_review[0]), true);
  assert.deepEqual(run.requests, [
    ['/utilities/problematic-files/album-combine', { album_key: input.key, keep_ref: 'dcr1.one', edition: true, confirmed: false }],
    ['/utilities/problematic-files/album-combine', { album_key: input.key, keep_ref: 'dcr1.one', edition: true, confirmed: true }],
    ['/utilities/album-combine-tags/job%201', null], ['/utilities/album-combine-tags/job%201', null]]);
  assert.deepEqual(run.toasts.map(toast => toast.slice(0, 2)), [
    ['Albums combined; their tags are being written.', 'info'], ['Albums combined.', 'success']]);
  assert.equal(run.confirmations[0].title, 'Combine the albums of this edition?');
  assert.equal(run.confirmations[0].message, 'Move 2 music files into "/m/Harbor Field/Tidal Atlas (CD 1)" and make the '
    + 'albums one album, "Tidal Atlas", with 2 discs? Every file takes that album title, its disc number and the '
    + 'disc count. Track numbers: disc 1: 1–2; disc 2: 1–2, 4. Folders left empty are removed.');
  assert.deepEqual(JSON.parse(JSON.stringify(run.refreshes)), [['problematic', true], 'view']);
  assert.equal(run.c.state.utility.albumCombinePending, null);
});

test('a tag save that fails ends with its reason naming the album, never at being written', async () => {
  const reason = 'The tags of "Tidal Atlas (CD 2)" were not written. Combine again to write the tags that are left.';
  for (const last of [job({ running: false, saved: 1, error: reason }),
    { ok: false, json: async () => ({ ok: false, error: 'This Combine is no longer known. Refresh Problematic Files.' }) }]) {
    const run = loadCombine([PREVIEW, CONFIRMED, last]);
    const input = edition();
    assert.equal(await run.c.performAlbumFolderCombine(input, input.folder_review[0]), false);
    const [kind, text] = [run.toasts.at(-1)[1], run.toasts.at(-1)[0]];
    assert.equal(kind, 'error');
    assert.ok(text === reason || text === 'This Combine is no longer known. Refresh Problematic Files.');
    assert.deepEqual(JSON.parse(JSON.stringify(run.refreshes)), [['problematic', true], 'view'],
      'the moves landed, so both surfaces refresh');
    assert.equal(run.c.state.utility.albumCombinePending, null);
  }
});

test('a refused preview names why and never asks or moves', async () => {
  const run = loadCombine([{ ok: false, json: async () => ({ ok: false, error: '"03 - Flood.flac" has no paired place on the release. Nothing was moved.' }) }]);
  const input = edition();
  assert.equal(await run.c.performAlbumFolderCombine(input, input.folder_review[0]), false);
  assert.equal(run.requests.length, 1);
  assert.deepEqual(run.confirmations, []);
  assert.deepEqual(run.toasts.at(-1).slice(0, 2), ['"03 - Flood.flac" has no paired place on the release. Nothing was moved.', 'error']);
});
