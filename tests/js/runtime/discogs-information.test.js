const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

function loadContext(answers = {}) {
  const requests = [];
  const context = {
    console, ButtonComponent, JSON, Promise,
    fetch: async (url) => {
      requests.push(url);
      const answer = answers[url];
      if (answer instanceof Error) throw answer;
      return { ok: answer !== undefined, status: answer === undefined ? 503 : 200, json: async () => ({ discogs: answer }) };
    },
  };
  context.window = context;
  vm.createContext(context);
  for (const file of ['markup-format-helpers.js', 'alert-components.js', 'compact-data-table.js', 'utility-list-builders.js',
    'discogs-information.js']) {
    const name = `music_app/static/js/runtime/${file}`;
    vm.runInContext(fs.readFileSync(path.join(repoRoot, name), 'utf8'), context, { filename: name });
  }
  return { context, requests };
}

const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const EDITION = {
  state: 'matched', fit: 'exact', score: 92, note: null, disc_position: null,
  reasons: [{ key: 'tracks', agrees: true, text: 'All 9 tracks agree' }, { key: 'barcode', agrees: true, text: 'Same barcode' }],
  release: { id: 600, title: 'Tidewater', year: '1998', country: 'UK', formats: ['2 × CD'], barcode: '0600000000017', released: '1998-03-09',
    labels: [{ id: 31, name: 'Quiet <Label>', catno: 'QL-001' }] },
  credits: [{ role: 'Written-By', names: ['Ada North', 'Bo Lind'], more: 3 }], credits_more: 2,
  others: [{ id: 601, title: 'Tidewater', year: '2011', country: 'Japan', label: 'Second', catno: null, formats: ['Vinyl'], score: 71, fit: 'strong' }],
};

test('the Discogs block names the edition, its label and the other editions; no score and no credits', () => {
  const { context } = loadContext();
  const html = context.buildDiscogsEditionHtml(EDITION);
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/600"/);
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/601"/);
  assert.doesNotMatch(html, /<Label>/, 'names are escaped');
  const shown = text(html);
  for (const part of ['Discogs', 'Release: Tidewater (1998)', 'Quiet &lt;Label&gt; · QL-001', 'Format 2 × CD', 'Country UK',
    'Barcode 0600000000017', 'Released 1998-03-09',
    'Matches All 9 tracks Barcode', 'Other editions that fit (1)', 'Tidewater (2011) Japan · Vinyl · Second']) assert.ok(shown.includes(part), `${part}\n${shown}`);
  // The score ranks editions and is shown nowhere; credits belong to Album Details.
  assert.doesNotMatch(html, /of 100|\b92\b|\b71\b|Fit|Credits|Written-By/);
  // The one fold left is the shared disclosure's inline variant: no class of this page styles it.
  assert.equal(html.match(/<details><summary class="utility-section-toggle utility-section-toggle--inline">/g)?.length, 1, html);
  assert.doesNotMatch(html, /musicbrainz-info__more/);
});

test('an edition MusicBrainz has settled is its link and the facts sent for it, without marks or other editions', () => {
  const { context } = loadContext();
  const settled = { ...EDITION, reasons: [], others: [],
    release: { id: 600, title: 'Tidewater', year: '1998', labels: EDITION.release.labels, barcode: null, released: null, country: null, formats: [] } };
  const html = context.buildDiscogsEditionHtml(settled);
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/600"/);
  assert.equal(text(html), 'Discogs Release: Tidewater (1998) Label Quiet &lt;Label&gt; · QL-001');
  // Discogs adds nothing: the link stands alone, also for the closest release of a missing edition.
  const bare = { ...settled, release: { ...settled.release, labels: [] } };
  assert.equal(text(context.buildDiscogsEditionHtml(bare)), 'Discogs Release: Tidewater (1998)');
  const closest = context.buildDiscogsEditionHtml({ ...bare, state: 'partial', fit: 'partial' });
  assert.equal(text(closest), 'Discogs Closest release: Tidewater (1998)');
  assert.match(closest, /href="https:\/\/www\.discogs\.com\/release\/600"/);
  assert.doesNotMatch(html + closest, /<details|ui-status-badge/);
  assert.doesNotMatch(closest, /<dl/, 'no empty list of facts');
});

const marks = (html) => [...html.matchAll(/<span class="ui-status-badge ui-status-badge--(\w+) ui-status-badge--compact"(?: title="([^"]*)")?>([^<]*)<\/span>/g)]
  .map(([, variant, title, label]) => [variant, label, title || '']);

test('what agrees is a short mark each in the Matches row, whatever the score; what speaks against is a warning mark', () => {
  const { context } = loadContext();
  const agreeing = [{ key: 'tracks', agrees: true, text: 'All 9 tracks agree' }, { key: 'lengths', agrees: true, text: 'Track lengths agree' }];
  // An edition with tells to compare (79) and one with the tracks alone (64): the same kind of marks, no number.
  const withTells = context.buildDiscogsEditionHtml({ ...EDITION, score: 79, reasons: [...agreeing,
    { key: 'barcode', agrees: true, text: 'Same barcode' }, { key: 'country', agrees: true, text: 'Released in UK' },
    { key: 'format', agrees: true, text: 'Format: CD' }] });
  assert.deepEqual(marks(withTells), [['neutral', 'All 9 tracks', 'All 9 tracks agree'], ['neutral', 'Track lengths', 'Track lengths agree'],
    ['neutral', 'Barcode', 'Same barcode'], ['neutral', 'Country', 'Released in UK'], ['neutral', 'Format', 'Format: CD']]);
  const tracksAlone = context.buildDiscogsEditionHtml({ ...EDITION, score: 64,
    reasons: [{ key: 'tracks', agrees: true, text: 'All 13 tracks agree' }, agreeing[1]] });
  assert.deepEqual(marks(tracksAlone), [['neutral', 'All 13 tracks', 'All 13 tracks agree'], ['neutral', 'Track lengths', 'Track lengths agree']]);
  for (const html of [withTells, tracksAlone]) assert.doesNotMatch(html, /of 100|\b79\b|\b64\b/);
  const against = context.buildDiscogsEditionHtml({ ...EDITION, state: 'partial', reasons: [
    { key: 'tracks', agrees: false, text: '7 of your 9 tracks are on it' }, { key: 'barcode', agrees: false, text: 'Another barcode' },
    { key: 'country', agrees: false, text: 'Released in Japan' }, { key: 'lengths', agrees: null, text: 'Discogs lists no track lengths' }] });
  assert.deepEqual(marks(against), [['warning', '7 of your 9 tracks are on it', ''], ['warning', 'Another barcode', ''],
    ['warning', 'Another country', 'Released in Japan'], ['info', 'Discogs lists no track lengths', '']]);
});

test('files another edition holds are named as bonus tracks, linking that edition', () => {
  const { context } = loadContext();
  const html = context.buildDiscogsEditionHtml({ ...EDITION,
    bonus: [{ id: 602, title: 'Tidewater', year: '2004', tracks: ['Night Ferry', 'Salt <Bells>'] }] });
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/602"/);
  assert.ok(text(html).includes('Bonus from another edition: Tidewater (2004) Night Ferry, Salt &lt;Bells&gt;'), text(html));
  assert.doesNotMatch(context.buildDiscogsEditionHtml(EDITION), /Bonus from another edition/);
});

test('the block makes no claim about MusicBrainz: no alert, and a mark beside the release only where no one release is chosen', () => {
  const { context } = loadContext();
  const mark = '<span class="ui-status-badge ui-status-badge--info ui-status-badge--compact">Edition from Discogs</span>';
  for (const note of [null, 'discogs_only', 'fits_better', 'names_edition']) {
    const html = context.buildDiscogsEditionHtml({ ...EDITION, note });
    assert.doesNotMatch(html, /on-page-alert|MusicBrainz does not say|no MusicBrainz match|Your match stays/, String(note));
    assert.equal(html.includes(mark), note === 'names_edition', String(note));
  }
  // The mark stands in the release's own line, after its link.
  assert.match(context.buildDiscogsEditionHtml({ ...EDITION, note: 'names_edition' }),
    /<p class="musicbrainz-info__line"><span>Release:<\/span><a [^>]*release\/600[^]*?<\/a><span class="ui-status-badge[^>]*>Edition from Discogs<\/span><\/p>/);
});

test('a partial edition is the closest one, and the release tag suggestions use shows when it is another', () => {
  const { context } = loadContext();
  const partial = text(context.buildDiscogsEditionHtml({ ...EDITION, state: 'partial' }, { id: 700, title: 'Tidewater', year: '1999' }));
  assert.ok(partial.includes('Closest release: Tidewater (1998)'));
  assert.ok(partial.includes('Used for tag suggestions: Tidewater (1999)'));
  assert.doesNotMatch(context.buildDiscogsEditionHtml(EDITION, { id: 600, title: 'Tidewater' }), /tag suggestions/);
});

test('an album not compared yet, without a release or never queued says just that', () => {
  const { context } = loadContext();
  assert.match(context.buildDiscogsEditionHtml({ state: 'waiting' }), /still waits/);
  assert.match(context.buildDiscogsEditionHtml({ state: 'not_found' }), /no release that matches/);
  const going = context.buildDiscogsEditionHtml({ state: 'not_found', reasons: [{ text: 'Your album is one file' }] });
  assert.match(going, /Your album is one file/);
  assert.doesNotMatch(going, /no release that matches/);
  assert.equal(text(context.buildDiscogsEditionHtml({ state: 'not_found' }, { id: 700, title: 'Tidewater' })), 'Discogs Release: Tidewater');
  assert.equal(context.buildDiscogsEditionHtml(null), '');
  // Named among the album's connected resources: neither named again nor called missing.
  assert.equal(context.buildDiscogsEditionHtml({ state: 'not_found' }, { id: 700, title: 'Tidewater' }, true), '');
  assert.equal(context.buildDiscogsEditionHtml(null, { id: 700, title: 'Tidewater' }, true), '');
});

const NOT_FOUND = { album_key: 'vela::tidewater', missing: 'album', compared: 0, closest: null, asked: ['“Tidewater” by Vela <Coast>', 'the barcode 0123'], seen: [
  { id: 700, title: 'Tidewater Demos', artist: 'Vela <Coast>', year: '2004', fits: ['Same artist', '5 of your 9 tracks'], why: 'Another title',
    discogs_url: 'https://www.discogs.com/release/700' }] };

test('an album Discogs lacks lists only suggested releases, each with what fits; no sentence, and no table without one', () => {
  const { context } = loadContext();
  context.AlbumHavenCapabilities = { allows: (action) => action === 'library.metadata_matches.review' };
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['Discogs: Missing the album'], discogs_lacks: NOT_FOUND });
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/700"/);
  assert.doesNotMatch(html, /<Coast>/, 'names are escaped');
  const shown = text(html);
  for (const part of ['Suggested release on Discogs', 'Fits and differs', 'Tidewater Demos', '2004', 'Same artist 5 of your 9 tracks Another title',
    'Not on Discogs']) assert.ok(shown.includes(part), `${part}\n${shown}`);
  // The label says the album is missing; what was asked is diagnosis and is not shown.
  assert.doesNotMatch(shown, /No release on Discogs|Asked for|Closest/);
  assert.match(html, /data-not-on-discogs="vela::tidewater"/);
  assert.match(html, /data-discogs-missing="album"/);
  const none = context.buildDiscogsLacksHtml({ ...NOT_FOUND, seen: [] });
  assert.doesNotMatch(none, /compact-data-table|utility-detected-table|utility-detail-meta/, 'the label and the action stand alone');
  assert.equal(text(none), 'Not on Discogs');
  context.AlbumHavenCapabilities = { allows: () => false };
  assert.doesNotMatch(context.buildDiscogsLacksHtml(NOT_FOUND), /data-not-on-discogs/);
});

test('an edition Discogs lacks says how many were compared and what differs from the closest one', () => {
  const { context } = loadContext();
  context.AlbumHavenCapabilities = { allows: (action) => action === 'library.metadata_matches.review' };
  const lacks = { ...NOT_FOUND, missing: 'edition', compared: 14, closest: { id: 600, title: 'Tidewater', artist: 'Vela', year: '1998',
    differs: ['1 of your 4 tracks is not on it: Lantern <Hill>', 'It has 2 discs, your album 1'], discogs_url: 'https://www.discogs.com/release/600' } };
  const html = context.buildMusicBrainzAlbumSectionsHtml({ problem_reasons: ['Discogs: Missing the edition'], discogs_lacks: lacks });
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/600"/);
  assert.doesNotMatch(html, /<Hill>|release\/700/, 'only the closest edition is shown');
  const shown = text(html);
  for (const part of ['Discogs has this album, but not this edition. None of the 14 editions compared fits your files.', 'Closest edition on Discogs',
    '1 of your 4 tracks is not on it: Lantern &lt;Hill&gt;', 'It has 2 discs, your album 1', 'Edition not on Discogs']) assert.ok(shown.includes(part), `${part}\n${shown}`);
  assert.match(html, /data-discogs-missing="edition"/);
  assert.ok(text(context.buildDiscogsLacksHtml({ ...lacks, compared: 1 })).includes('The one edition compared does not fit your files.'));
  assert.doesNotMatch(shown, /Proposed edition/);
});

test('an edition that holds part of the files is proposed, with its page and what differs', () => {
  const { context } = loadContext();
  const html = context.buildDiscogsLacksHtml({ ...NOT_FOUND, missing: 'edition', compared: 14, proposed: true,
    closest: { id: 600, title: 'Tidewater', artist: 'Vela', year: '1998', differs: ['1 of your 4 tracks is not on it: Lantern'],
      discogs_url: 'https://www.discogs.com/release/600' } });
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/600"/);
  const shown = text(html);
  for (const part of ['None of the 14 editions compared fits all your files. The proposed one holds part of them.',
    'Proposed edition on Discogs', '1 of your 4 tracks is not on it: Lantern']) assert.ok(shown.includes(part), `${part}\n${shown}`);
  assert.doesNotMatch(shown, /Closest edition/);
});

function dismissing(ok) {
  const { context } = loadContext();
  const seen = { requests: [], reloads: 0, toasts: [] };
  context.fetch = async (url, options) => { seen.requests.push([options.method, url, JSON.parse(options.body)]); return { ok }; };
  context.loadProblematicFiles = async (force) => { assert.equal(force, true); seen.reloads += 1; };
  context.showToast = (message, tone) => seen.toasts.push([tone, message]);
  return { context, seen };
}

test('Not on Discogs sends the album once however often it is clicked and reads the list again', async () => {
  const { context, seen } = dismissing(true);
  await Promise.all([context.keepAlbumOffDiscogs('a::b', 'edition'), context.keepAlbumOffDiscogs('a::b', 'edition')]);
  assert.deepEqual(seen.requests, [['POST', '/api/discogs/albums/not-on-discogs', { album_key: 'a::b', missing: 'edition' }]]);
  assert.equal(seen.reloads, 1);
  assert.deepEqual(seen.toasts, []);
});

test('a Not on Discogs for an album a later check answered otherwise reads the list again', async () => {
  const { context, seen } = dismissing(false);
  context.fetch = async () => ({ ok: false, status: 404 });
  await context.keepAlbumOffDiscogs('a::b', 'edition');
  assert.equal(seen.reloads, 1);
  assert.deepEqual(seen.toasts, []);
});

test('a Not on Discogs that could not be saved says so, keeps the list and can be tried again', async () => {
  const { context, seen } = dismissing(false);
  await context.keepAlbumOffDiscogs('a::b');
  await context.keepAlbumOffDiscogs('a::b');
  assert.equal(seen.requests.length, 2);
  assert.equal(seen.reloads, 0);
  assert.equal(seen.toasts[0][0], 'error');
});

test('a click on the Not on Discogs button in the detail reaches it', () => {
  const { context } = loadContext();
  const kept = [];
  context.keepAlbumOffDiscogs = (...sent) => kept.push(sent);
  const button = { dataset: { notOnDiscogs: 'a::b', discogsMissing: 'album' } };
  const event = { type: 'click', preventDefault() {}, target: { closest: (selector) => (selector === '[data-not-on-discogs]' ? button : null) } };
  assert.equal(context.handleMusicBrainzArtistProblemEvent(event), true);
  assert.deepEqual(kept, [['a::b', 'album']]);
});
