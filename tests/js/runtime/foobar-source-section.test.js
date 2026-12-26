const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtime = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');

function load(status, owner = {}) {
  const context = {
    state: { utility: { foobarSource: { status, ...owner } } },
    escapeHtml: value => String(value ?? '').replace(/[&<>"]/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[character])),
    Intl,
  };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(runtime, '..', 'path-input.js'), 'utf8'), context);
  context.ButtonComponent = { renderActionButton: options => `<button${options.disabled ? ' disabled' : ''} ${Object.keys(options.attributes || {}).join(' ')}></button>`, renderButton: options => `<button${options.disabled ? ' disabled' : ''} ${Object.keys(options.attributes || {}).join(' ')}>${options.label}</button>` };
  for (const name of ['gallery-main-components.js', 'utility-list-builders.js', 'album-track-table.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, name), 'utf8'), context);
  }
  return context;
}

const PREVIEW = { songs: 1200, matched: 1100, plays: 5000, exact_times: 3000, shared: 900, only_foobar: 4100, rated: 70, corrected: 12 };

test('before a source is chosen the section asks for a path and a time zone', () => {
  const html = load({ phase: 'not_chosen', can_manage: true }).buildFoobarSourceSection();
  assert.match(html, /data-foobar-source-field="location"/);
  assert.match(html, /data-foobar-source-field="zone"/);
  assert.match(html, /<button data-foobar-source-choose>Read<\/button>/);
});

test('the folder button works only where the server offers folder browsing', () => {
  const section = status => load({ phase: 'not_chosen', can_manage: true, ...status }).buildFoobarSourceSection();
  assert.match(section({ can_browse: true }), /<button data-path-input-browse[^>]* data-foobar-source-browse>/);
  assert.match(section({ can_browse: false }), /<button disabled [^>]*data-foobar-source-browse>/);
  assert.match(section({ can_browse: false }), /<button data-foobar-source-choose>Read<\/button>/);
});

test('someone who may not manage the source can read the section but not act', () => {
  const html = load({ phase: 'not_chosen', can_manage: false }).buildFoobarSourceSection();
  assert.match(html, /<button disabled data-foobar-source-choose>/);
  assert.match(html, /<input[^>]* disabled data-foobar-source-field="location"/);
});

test('the preview shows what would be imported and changes nothing until Import', () => {
  const html = load({ phase: 'preview', imported: false, can_manage: true, kind: 'folder', location: 'D:\\foobar', preview: PREVIEW }).buildFoobarSourceSection();
  assert.match(html, /Nothing is changed yet/);
  assert.match(html, /<dt>Plays only foobar2000 has<\/dt><dd>4,100<\/dd>/);
  assert.match(html, /<dt>Same play in another source, counted once<\/dt><dd>900<\/dd>/);
  assert.match(html, /<dt>Play times corrected by an hour<\/dt><dd>12<\/dd>/);
  assert.match(html, /<button data-foobar-source-import>Import<\/button>/);
  assert.doesNotMatch(html, /foobar-source-sync|data-foobar-source-backward/);
});

test('an imported folder offers Sync and, under it, Backward sync with its note', () => {
  const status = { phase: 'ready', imported: true, can_manage: true, kind: 'folder', location: 'D:\\foobar', preview: PREVIEW, sync_enabled: false, write_back_enabled: false };
  let html = load(status).buildFoobarSourceSection();
  assert.match(html, /id="foobar-source-sync"[^>]*aria-checked="false"/);
  assert.match(html, /data-foobar-source-backward\s+disabled/);
  html = load({ ...status, sync_enabled: true, write_back_enabled: true, write_back_waiting: 3 }).buildFoobarSourceSection();
  assert.match(html, /id="foobar-source-sync"[^>]*aria-checked="true"/);
  assert.match(html, /data-foobar-source-backward checked\s*>/);
  assert.match(html, /writes only while foobar2000 is closed/);
  assert.match(html, /3 plays are waiting for foobar2000 to close/);
  assert.doesNotMatch(html, /data-foobar-backward-error/);
  // Backward sync that turned itself off says why, beside its note.
  html = load({ ...status, sync_enabled: true, write_back_error: 'Backward sync was turned off: <unknown layout>.' }).buildFoobarSourceSection();
  assert.match(html, /data-foobar-backward-error>Backward sync was turned off: &lt;unknown layout&gt;\.</);
  assert.match(html, /data-foobar-source-backward\s+>/);
});

test('an export file cannot take backward sync and says why', () => {
  const html = load({ phase: 'ready', imported: true, can_manage: true, kind: 'text', preview: PREVIEW, sync_enabled: true }).buildFoobarSourceSection();
  assert.match(html, /data-foobar-source-backward\s+disabled/);
  assert.match(html, /an export file cannot be written to/);
});

test('a read error is shown with the source', () => {
  const html = load({ phase: 'failed', imported: false, can_manage: true, kind: 'folder', location: 'D:\\x', preview: {}, error: 'This folder has no foobar2000 database.' }).buildFoobarSourceSection();
  assert.match(html, /data-foobar-source-error>This folder has no foobar2000 database\./);
  assert.match(html, /<button data-foobar-source-remove>Cancel<\/button>/);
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
