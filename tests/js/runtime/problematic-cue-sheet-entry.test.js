// A CUE sheet whose audio has no album is a Problematic Files entry of its own (owner, 2026-12-11: "Show them in
// PF list only (not in the library). With proper type."): its row and detail name the sheet and the problem, its
// type is a filter like every other, and it never asks for an album detail.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

const TYPE = 'CUE sheet without album';
const MESSAGE = 'The audio file this CUE sheet plays has no album in the library.';

function cueSheet(overrides = {}) {
  return {
    key: 'cue-sheet::0123456789abcdef01234567', entity_kind: 'cue_sheet', name: 'AlbumHaven-CUE-No-Album.cue',
    album_artist: '', cue_title: '', cue_source_kind: 'external', track_count: 3, track_paths: [],
    problem_reasons: [TYPE], problem_message: MESSAGE, detail_loaded: false, ...overrides,
  };
}

function album(overrides = {}) {
  return {
    key: 'owner::plain', name: 'Plain Album', album_artist: 'Owner', year: 2026, track_count: 1,
    problem_reasons: ['Missing cover art'], detail_loaded: false, ...overrides,
  };
}

function loadContext(items) {
  const requests = [];
  const context = {
    console,
    ButtonComponent,
    state: { utility: { problematicFiles: items, problematicArtistItems: [], problematicServerSearchItems: [],
      selectedProblematicKey: items[0]?.key || '', selectedProblemFilters: [], problematicFilesComplete: true,
      detailLoadPromises: {} } },
    document: { querySelector: () => null },
    window: {},
    buildAlbumArtboxHtml: ({ label }) => `<span class="artbox" aria-label="${label}"></span>`,
    buildOnPageAlertHtml: ({ title }) => `<div class="on-page-alert">${title}</div>`,
    fetch: async (url) => { requests.push(url); throw new Error('no request expected'); },
  };
  vm.createContext(context);
  for (const file of [
    'music_app/static/js/runtime/markup-format-helpers.js',
    'music_app/static/js/runtime/alert-components.js',
    'music_app/static/js/runtime/compact-data-table.js',
    'music_app/static/js/runtime/utility-list-builders.js',
    'music_app/static/js/runtime/player-and-waveform.js',
    'music_app/static/js/runtime/utility-loaders-and-cover-lookup.js',
  ]) {
    vm.runInContext(read(file), context, { filename: file });
  }
  return { context, requests };
}

test('a CUE sheet row names the sheet with its type under it, and no album artwork', () => {
  const { context } = loadContext([cueSheet()]);
  const options = context.getProblematicAlbumNavigationOptions(cueSheet(), false);
  assert.equal(options.label, 'AlbumHaven-CUE-No-Album.cue');
  assert.equal(options.subtitle, `CUE sheet · ${TYPE}`);
  assert.equal(options.attributes['data-problematic-album-key'], 'cue-sheet::0123456789abcdef01234567');
  assert.match(options.artworkHtml, /aria-label="CUE sheet AlbumHaven-CUE-No-Album.cue"/);
  assert.equal(options.year, undefined, 'a sheet has no album year');
});

test('its type is a filter of the list that keeps the sheet and drops the albums', () => {
  const sheet = cueSheet();
  const plain = album();
  const { context } = loadContext([plain, sheet]);
  assert.deepEqual([...context.getProblemReasonTypes()], ['CUE sheet without album', 'Missing cover art']);
  assert.equal(context.albumMatchesProblemFilters(sheet, [TYPE]), true);
  assert.equal(context.albumMatchesProblemFilters(plain, [TYPE]), false);
  assert.equal(context.albumMatchesProblemFilters(sheet, ['Missing cover art']), false);
});

test('its detail names the sheet, its facts, its type and the problem message, with no album actions', () => {
  const { context } = loadContext([cueSheet()]);
  const html = context.buildCueSheetProblemDetail(cueSheet({ album_artist: 'Owner', cue_title: 'Night Rip' }));
  assert.match(html, /<h3 class="utility-detail-title">AlbumHaven-CUE-No-Album\.cue<\/h3>/);
  assert.match(html, />CUE sheet</);
  assert.match(html, /Performer: Owner/);
  assert.match(html, /Title: Night Rip/);
  assert.match(html, /3 tracks/);
  assert.match(html, new RegExp(`data-alert-label="error">${TYPE}<`));
  assert.match(html, new RegExp(MESSAGE.replace('.', '\\.')));
  assert.doesNotMatch(html, /data-open-tag-editor|data-open-problematic-album-folder|data-fetch-problematic-cover/);
  assert.match(context.buildCueSheetProblemDetail(cueSheet({ cue_source_kind: 'embedded' })),
    /CUE sheet embedded in its audio file/);
});

test('selecting a sheet never requests an album detail', async () => {
  const sheet = cueSheet();
  const { context, requests } = loadContext([sheet]);
  assert.equal(await context.loadProblematicAlbumDetail(sheet.key), sheet);
  assert.deepEqual(requests, []);
});

// Owner, 2026-12-11: "you need to put path to the cue sheet, so user can open it. and obviously open folder, if
// the way user operates the app allows for that. for owners only"; "The path should be the path to the folder, not
// to the file". The server sends the sheet's folder to path readers only, and allows opening it only to an owner
// on a client that can open one.
const ownerSheet = (openLocation) => cueSheet({
  open_directory_paths: ['D:\\Music\\Owner\\Untagged Rip'],
  allowed_actions: { 'library.files.open_location': openLocation, 'library.paths.read': true },
});

test('an owner on a client that opens folders sees the sheet folder and Open In File Explorer', () => {
  const { context } = loadContext([ownerSheet(true)]);
  const html = context.buildCueSheetProblemDetail(ownerSheet(true));
  assert.match(html, /data-problematic-detail-folders="cue"><span class="utility-detail-meta-label">Path:<\/span>/);
  assert.match(html, /<span class="utility-detail-meta-value" data-problematic-detail-folder>D:\\Music\\Owner\\Untagged Rip<\/span>/);
  assert.doesNotMatch(html, /AlbumHaven-CUE-No-Album\.cue<\/span>/, 'the Path row names the folder, not the file');
  const [button] = html.match(/<button[^>]*data-open-problematic-album-folder="1"[^>]*>/g) || [];
  assert.ok(button, 'the detail offers Open In File Explorer');
  assert.match(button, /aria-label="Open In File Explorer"/);
  assert.doesNotMatch(button, /\sdisabled/);
});

test('a client that cannot open folders shows the owner the folder but no folder action', () => {
  const { context } = loadContext([ownerSheet(false)]);
  const html = context.buildCueSheetProblemDetail(ownerSheet(false));
  assert.match(html, /data-problematic-detail-folder>D:\\Music/);
  assert.doesNotMatch(html, /data-open-problematic-album-folder/);
});

test('a reader the server sends no path shows neither the path nor the folder action', () => {
  const sheet = cueSheet({ allowed_actions: { 'library.files.open_location': false, 'library.paths.read': false } });
  const { context } = loadContext([sheet]);
  const html = context.buildCueSheetProblemDetail(sheet);
  assert.doesNotMatch(html, /data-problematic-detail-folders|data-open-problematic-album-folder|D:\\/);
});

// Owner, 2026-12-11: "All labels should start left edge under the info block". The problem label follows the
// entry's header as an album's does (buildDetectedProblemsHtml), where the shared row aligns it with the info block;
// the Path row is a line of the info block, as an album's.
test('the problem label follows the header like an album\'s and the Path row is a line of the info block', () => {
  const { context } = loadContext([ownerSheet(true)]);
  const html = context.buildCueSheetProblemDetail(ownerSheet(true));
  const header = html.indexOf('<div class="utility-detail-header" data-cue-sheet-problem=');
  const summary = html.indexOf('<div class="utility-detail-summary">');
  const folderRow = html.indexOf('data-problematic-detail-folders="cue"');
  const actions = html.indexOf('<div class="utility-detail-header-actions">');
  const labels = html.indexOf('<div class="utility-album-problem-labels">');
  assert.ok(header === 0 && header < summary && summary < folderRow && folderRow < actions, 'Path sits in the info block');
  assert.equal(html.slice(0, labels).trimEnd().endsWith('</div>\n    </div>'), true, 'the label row starts after the header');
  assert.equal(html.slice(summary, actions).includes('utility-album-problem-labels'), false);
  assert.match(html.slice(labels), new RegExp(`^<div class="utility-album-problem-labels"><[^>]*data-alert-label="error">${TYPE}<`));
});
