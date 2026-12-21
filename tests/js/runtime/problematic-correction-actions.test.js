// Problematic Files: an album whose MusicBrainz or Discogs changes wait for approval offers Go to Edits Queue and
// Approve beside them. Approve goes through Edits Queue's own approve route; Go to Edits Queue opens the queue at
// the album's first waiting row.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (relative) => fs.readFileSync(path.join(repoRoot, relative), 'utf8');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

const row = (overrides) => ({ field: 'album', label: 'Album title', disc_number: 1, track_number: 1,
  current_value: 'Lanterns', proposed_value: 'Lanterns Over Water', kind: 'title', mode: 'review', state: 'pending',
  source: 'discogs', ...overrides });

function albumItem(rows = [row(), row({ field: 'album_artist', label: 'Album artist', current_value: 'Harbor Field',
  proposed_value: 'Various Artists', kind: 'album_artist' })]) {
  return { key: 'album:lanterns', name: 'Lanterns', album_artist: 'Harbor Field', year: 2004, detail_loaded: true,
    tracks: [], problem_reasons: [], musicbrainz_correction: { album_key: 'lanterns', review_count: rows.length, corrections: rows } };
}

function loadContext(item, { allowed = true, response = { ok: true, status: 200, body: { decided: 2 } } } = {}) {
  const events = [];
  const context = {
    console, ButtonComponent,
    state: { utility: { problematicFiles: [item], selectedProblematicKey: item.key } },
    document: { querySelector: () => null },
    window: { open: () => {}, AlbumHavenCapabilities: { allows: (capability) => allowed && capability === 'library.metadata_matches.review' } },
    setTimeout: (callback) => { callback(); return 1; },
    clearTimeout: () => {},
    buildUtilityAlbumArtbox: (_album, { label }) => `<span class="album-artbox" aria-label="${label}"></span>`,
    showToast: (message, tone) => events.push(`toast:${tone}:${message}`),
    fetch: async (url, options) => {
      events.push({ url, body: JSON.parse(options.body) });
      return { ok: response.ok, status: response.status, json: async () => response.body };
    },
  };
  vm.createContext(context);
  for (const name of ['markup-format-helpers', 'alert-components', 'compact-data-table', 'utility-list-builders', 'musicbrainz-corrections']) {
    vm.runInContext(read(`music_app/static/js/runtime/${name}.js`), context);
  }
  context.loadProblematicAlbumDetail = async (key, force) => events.push(`reload:${key}:${force}`);
  context.renderProblematicFiles = () => events.push('render');
  context.openEditsQueueRow = (key) => events.push({ open: key });
  return { context, events };
}

const click = (context, attribute) => context.handleMusicBrainzArtistProblemEvent({
  type: 'click', preventDefault() {},
  target: { matches: () => false, closest: (selector) => (selector === `[${attribute}]` ? { disabled: false, getAttribute: () => '1' } : null) },
});
const settle = () => new Promise((resolve) => setImmediate(resolve));
const actionsOf = (html) => html.match(/<div class="utility-detected-actions">[\s\S]*?<\/div>/)?.[0] || '';

test('waiting changes offer Go to Edits Queue, then Approve, after the changes table', () => {
  const item = albumItem();
  const html = loadContext(item).context.buildMusicBrainzCorrectionHtml(item);
  const actions = actionsOf(html);

  assert.ok(html.indexOf('utility-detected-actions') > html.indexOf('utility-detected-table'));
  assert.match(actions, /class="[^"]*ui-button--secondary[^"]*"[^>]*data-problematic-edits-queue-open="1"[^>]*>[\s\S]*?Go to Edits Queue[\s\S]*?class="[^"]*ui-button--primary[^"]*"[^>]*data-problematic-edits-queue-approve="1"[^>]*>[\s\S]*?Approve/);
});

test('no buttons without the review capability, or when nothing waits', () => {
  const item = albumItem();
  assert.equal(actionsOf(loadContext(item, { allowed: false }).context.buildMusicBrainzCorrectionHtml(item)), '');
  const settled = albumItem([row({ state: 'approved' }), row({ mode: 'auto', state: 'applied' })]);
  assert.equal(actionsOf(loadContext(settled).context.buildMusicBrainzCorrectionHtml(settled)), '');
});

test('Approve sends exactly the waiting rows to Edits Queue\'s approve route, says so, and reloads the album', async () => {
  const item = albumItem([...albumItem().musicbrainz_correction.corrections, row({ state: 'approved', field: 'year' })]);
  const { context, events } = loadContext(item);

  assert.equal(click(context, 'data-problematic-edits-queue-approve'), true);
  await settle();

  const sent = events.filter((event) => event.url);
  assert.deepEqual(sent.map((event) => event.url), ['/api/musicbrainz/corrections/rows/approve']);
  assert.deepEqual(sent[0].body, { section: 'review', rows: [
    { album_key: 'lanterns', field: 'album', disc_number: 1, track_number: 1, current_value: 'Lanterns', proposed_value: 'Lanterns Over Water' },
    { album_key: 'lanterns', field: 'album_artist', disc_number: 1, track_number: 1, current_value: 'Harbor Field', proposed_value: 'Various Artists' },
  ] });
  assert.ok(events.includes('toast:success:2 changes approved.'));
  assert.ok(events.includes('reload:album:lanterns:true'));
});

test('a refused approval shows the reason and keeps the album as it is', async () => {
  const item = albumItem();
  const { context, events } = loadContext(item, { response: { ok: false, status: 409, body: { detail: 'The change is no longer waiting.' } } });

  click(context, 'data-problematic-edits-queue-approve');
  await settle();

  assert.ok(events.includes('toast:error:The change is no longer waiting.'));
  assert.equal(events.some((event) => String(event).startsWith('reload:')), false);
});

test('Go to Edits Queue opens the queue at the album\'s first waiting row', () => {
  const item = albumItem([row({ state: 'approved', field: 'year' }), ...albumItem().musicbrainz_correction.corrections]);
  const { context, events } = loadContext(item);

  click(context, 'data-problematic-edits-queue-open');

  // The call comes from the page's realm: compare its plain values.
  assert.deepEqual(JSON.parse(JSON.stringify(events.filter((event) => event.open).map((event) => event.open))), [{
    album_key: 'lanterns', field: 'album', disc_number: 1, track_number: 1, current_value: 'Lanterns',
    proposed_value: 'Lanterns Over Water', kind: 'title' }]);
});
