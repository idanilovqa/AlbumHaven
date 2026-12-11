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
