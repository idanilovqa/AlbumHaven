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
    'problematic-detail-builders.js', 'album-page-link.js', 'discogs-information.js']) {
    const name = `music_app/static/js/runtime/${file}`;
    vm.runInContext(fs.readFileSync(path.join(repoRoot, name), 'utf8'), context, { filename: name });
  }
  return { context, requests };
}

const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const EDITION = {
  state: 'matched', fit: 'exact', score: 92, note: null, disc_position: null,
  matches_on: ['Track titles', 'Track lengths'], differs: [], notes: [], bonus: [],
  release: { id: 600, title: 'Tidewater', year: '1998', country: 'UK', formats: ['2 × CD'], barcode: '0600000000017', released: '1998-03-09',
    labels: [{ id: 31, name: 'Quiet <Label>', catno: 'QL-001' }] },
  credits: [{ role: 'Written-By', names: ['Ada North', 'Bo Lind'], more: 3 }], credits_more: 2,
  others: [{ id: 601, title: 'Tidewater', year: '2011', country: 'Japan', label: 'Second', catno: null, formats: ['Vinyl'], score: 71, fit: 'strong' }],
};
const USED = { id: 600, title: 'Tidewater', year: '1998', labels: [{ name: 'Quiet <Label>', catno: 'QL-001' }], formats: ['2 × CD'], country: 'UK',
  matches_on: ['Track titles', 'Track lengths'] };
// [name, value] of every row of the sheet.
const sheet = (html) => [...html.matchAll(/<span class="fact-sheet__name">(.*?)<\/span>[\s\S]*?<span class="fact-sheet__value">([\s\S]*?)<\/span><\/div>/g)]
  .map(([, name, value]) => [name, text(value)]);

test('the Discogs section is one sheet of facts with the other editions folded under it; no score and no credits', () => {
  const { context } = loadContext();
  const html = context.buildDiscogsInfoHtml(EDITION);
  assert.match(html, /^<div class="fact-sheet">/, 'the window gives it its heading');
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/600"/);
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/601"/);
  assert.doesNotMatch(html, /<Label>/, 'names are escaped');
  assert.deepEqual(sheet(html), [['Release', 'Tidewater 1998'], ['Label', 'Quiet &lt;Label&gt; QL-001'], ['Format', '2 × CD'], ['Country', 'UK'],
    ['Released', '1998-03-09'], ['Barcode', '0600000000017'], ['Matches on', 'Track titles Track lengths']]);
  assert.match(text(html), /Other editions that fit \(1\) Tidewater \(2011\) Japan · Vinyl · Second$/);
  // The score ranks editions and is shown nowhere; credits belong to Album Details.
  assert.doesNotMatch(html, /of 100|\b92\b|\b71\b|Fit|Credits|Written-By|<dl/);
});

test('the sheet looks the same whether the edition check or another job stored the release', () => {
  const { context } = loadContext();
  const bare = { ...EDITION, others: [], release: { ...EDITION.release, barcode: null, released: null } };
  const alone = context.buildDiscogsInfoHtml(null, USED);
  assert.equal(context.buildDiscogsInfoHtml(bare), alone);
  assert.equal(context.buildDiscogsInfoHtml(bare, USED), alone, 'the same release is named once');
  assert.deepEqual(sheet(alone).map(([name]) => name), ['Release', 'Label', 'Format', 'Country', 'Matches on']);
  // What only the other job knows of the same release fills its rows; a fact nobody knows has none.
  const unknown = { ...bare, matches_on: [], release: { id: 600, title: 'Tidewater', year: '1998', labels: [], formats: [], country: null } };
  assert.equal(context.buildDiscogsInfoHtml(unknown, USED), alone);
  assert.deepEqual(sheet(context.buildDiscogsInfoHtml(unknown)), [['Release', 'Tidewater 1998']]);
});

test('what differs is marked and what is only to be known stands as a note', () => {
  const { context } = loadContext();
  const html = context.buildDiscogsInfoHtml({ ...EDITION, state: 'partial', others: [], matches_on: ['Track lengths'],
    differs: ['7 of your 9 tracks are on it'], notes: ['2 other editions were not compared'] });
  const rows = Object.fromEntries(sheet(html));
  assert.equal(rows['Closest release'], 'Tidewater 1998');
  assert.equal(rows.Release, undefined);
  assert.deepEqual([rows['Matches on'], rows.Differs, rows.Note], ['Track lengths', '7 of your 9 tracks are on it', '2 other editions were not compared']);
  assert.ok(html.includes(context.buildAlertLabelHtml({ severity: 'warning', message: '7 of your 9 tracks are on it', wrap: true })));
});

test('files another edition holds are named as bonus tracks, linking that edition', () => {
  const { context } = loadContext();
  const html = context.buildDiscogsInfoHtml({ ...EDITION,
    bonus: [{ id: 602, title: 'Tidewater', year: '2004', tracks: ['Night Ferry', 'Salt <Bells>'] }] });
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/602"/);
  assert.equal(Object.fromEntries(sheet(html))['Bonus tracks from'], 'Tidewater 2004 Night Ferry, Salt &lt;Bells&gt;');
  assert.doesNotMatch(context.buildDiscogsInfoHtml(EDITION), /Bonus tracks from/);
});

test('the section makes no claim about MusicBrainz: no alert, and a mark beside the release only where no one release is chosen', () => {
  const { context } = loadContext();
  for (const note of [null, 'discogs_only', 'fits_better', 'names_edition']) {
    const html = context.buildDiscogsInfoHtml({ ...EDITION, note });
    assert.doesNotMatch(html, /on-page-alert|MusicBrainz/, String(note));
    assert.equal(sheet(html)[0][1], `Tidewater 1998${note === 'names_edition' ? ' Edition from Discogs' : ''}`);
  }
});

test('the release the tags are compared with has a row of its own only when it is another one', () => {
  const { context } = loadContext();
  const other = context.buildDiscogsInfoHtml({ ...EDITION, release: { id: 600, title: 'Tidewater', year: '1998' }, matches_on: [] },
    { ...USED, id: 700, year: '1999' });
  assert.deepEqual(sheet(other), [['Release', 'Tidewater 1998'], ['Used for tags', 'Tidewater 1999']], 'its facts are not the shown release\u2019s');
  assert.doesNotMatch(context.buildDiscogsInfoHtml(EDITION, USED), /Used for tags/);
});

test('the release the user connected is the one shown, whatever a job found', () => {
  const { context } = loadContext();
  const given = { ...USED, id: 800, title: 'Tidewater Reissue', matches_on: [] };
  assert.equal(context.buildDiscogsInfoHtml(EDITION, USED, given), context.buildDiscogsInfoHtml(null, given));
  assert.doesNotMatch(context.buildDiscogsInfoHtml(EDITION, USED, given), /Used for tags|Other editions/);
  assert.equal(context.buildDiscogsInfoHtml({ state: 'waiting' }, null, given), context.buildDiscogsInfoHtml(null, given), 'nothing is awaited');
  // The release a job found too keeps what was compared.
  assert.equal(context.buildDiscogsInfoHtml(EDITION, null, { ...given, id: 600 }), context.buildDiscogsInfoHtml(EDITION));
  assert.equal(context.buildDiscogsInfoHtml(null, USED, { ...given, id: 600 }), context.buildDiscogsInfoHtml(null, USED));
});

test('an album not compared yet, without a release or never queued says just that', () => {
  const { context } = loadContext();
  assert.match(context.buildDiscogsInfoHtml({ state: 'waiting' }), /still waits/);
  assert.match(context.buildDiscogsInfoHtml({ state: 'not_found' }), /no release that matches/);
  const going = context.buildDiscogsInfoHtml({ state: 'not_found', reasons: [{ text: 'Your album is one file' }] });
  assert.match(going, /Your album is one file/);
  assert.doesNotMatch(going, /no release that matches/);
  assert.equal(context.buildDiscogsInfoHtml(null), '');
  // A release another job found: never called missing; that a comparison still waits is said under it.
  assert.equal(context.buildDiscogsInfoHtml({ state: 'not_found' }, USED), context.buildDiscogsInfoHtml(null, USED));
  assert.match(text(context.buildDiscogsInfoHtml({ state: 'waiting' }, USED)), /Track lengths This album still waits to be compared with Discogs editions\.$/);
});

const NOT_FOUND = { album_key: 'vela::tidewater', missing: 'album', compared: 0, closest: null, asked: ['“Tidewater” by Vela <Coast>', 'the barcode 0123'], seen: [
  { id: 700, title: 'Tidewater Demos', artist: 'Vela <Coast>', year: '2004', fits: ['6 of your 9 tracks', 'Same artist'], why: 'Another title',
    discogs_url: 'https://www.discogs.com/release/700' }] };
const TRACKS = [
  { position: '3', title: 'Paper <Boats>', seconds: 200, remote_position: '', remote_title: '', remote_seconds: 0, change: 'absent' },
  { position: '4', title: 'Low Tide', seconds: 300, remote_position: '4', remote_title: 'Low Tide', remote_seconds: 95, change: 'length' },
  { position: '5', title: 'Lantern', seconds: 180, remote_position: '5', remote_title: 'Lantern Hill', remote_seconds: 180, change: 'title' },
  { position: '', title: '', seconds: 0, remote_position: '9', remote_title: 'Iron', remote_seconds: 120, change: 'missing' }];
const CLOSEST = { id: 600, title: 'Tidewater', artist: 'Vela', year: '1998', fits: ['Same artist'], tracks: [], album_differs: [],
  differs: ['1 of your 4 tracks is not on it: Lantern <Hill>', 'It has 2 discs, your album 1'], discogs_url: 'https://www.discogs.com/release/600' };
const NO_EDITION = { ...NOT_FOUND, missing: 'edition', compared: 14, closest: CLOSEST };
const albumOf = (lacks, extra) => ({ key: 'a', name: 'Tidewater', album_artist: 'Vela', musicbrainz_album_key: 'vela::tidewater', discogs_lacks: lacks, ...extra });
function allowing(...actions) {
  const { context } = loadContext();
  context.AlbumHavenCapabilities = { allows: (action) => actions.includes(action) };
  return context;
}
const OWNER = ['library.metadata_matches.review', 'library.album_identity.edit'];
const buttons = (html) => [...html.matchAll(/<button type="button"[^>]*>[\s\S]*?<\/button>/g)].map(([button]) => [text(button), / disabled/.test(button)]);

test('an album Discogs lacks lists the suggested releases with their evidence, a search and what was looked at', () => {
  const context = allowing(...OWNER);
  const html = context.buildDiscogsLacksHtml(albumOf(NOT_FOUND));
  assert.match(html, /ui-external-link--discogs ui-external-link--icon-only" href="https:\/\/www\.discogs\.com\/release\/700"/);
  assert.doesNotMatch(html, /<Coast>/, 'names are escaped');
  const shown = text(html);
  for (const part of ['Suggested releases on Discogs', 'Tidewater Demos Vela &lt;Coast&gt; · 2004 · Another title', 'Evidence 6 of your 9 tracks Same artist',
    'Search for it: Discogs Google Yandex', 'What was looked at (2)', 'The barcode 0123']) assert.ok(shown.includes(part), `${part}\n${shown}`);
  // The label says the album is missing.
  assert.doesNotMatch(shown, /No release on Discogs|Closest|editions compared/);
  assert.deepEqual(buttons(html), [['Not on Discogs', false], ['Apply', false]], 'the solid button rightmost; the only suggestion is picked');
  assert.match(html, /data-not-on-discogs="vela::tidewater" data-discogs-missing="album"/);
  const none = context.buildDiscogsLacksHtml(albumOf({ ...NOT_FOUND, seen: [] }));
  assert.doesNotMatch(none, /compact-data-table-row|Suggested/);
  assert.ok(text(none).startsWith('No matching release was found on Discogs.'), text(none));
  assert.doesNotMatch(shown, /No matching release/);
  assert.deepEqual(buttons(none), [['Not on Discogs', false]]);
});

test('of several suggestions none is picked beforehand, and "Apply" waits for a pick', () => {
  const context = allowing(...OWNER);
  const two = { ...NOT_FOUND, seen: [...NOT_FOUND.seen, { ...NOT_FOUND.seen[0], id: 701, discogs_url: 'https://www.discogs.com/release/701' }] };
  const open = context.buildDiscogsLacksHtml(albumOf(two));
  assert.doesNotMatch(open, / checked /);
  assert.deepEqual(buttons(open).at(-1), ['Apply', true]);
  const picked = context.buildDiscogsLacksHtml(albumOf(two, { discogs_suggestion: '701' }));
  assert.match(picked, /value="701" checked /);
  assert.deepEqual(buttons(picked).at(-1), ['Apply', false]);
  // While it is being connected, and once it is.
  assert.deepEqual(buttons(context.buildDiscogsLacksHtml(albumOf(two, { discogs_suggestion: '701', musicbrainz_link_ui: { busy: true } }))).at(-1), ['Apply', true]);
  assert.deepEqual(buttons(context.buildDiscogsLacksHtml(albumOf(two, { discogs_suggestion: '701',
    musicbrainz_resources: [{ url: 'https://www.discogs.com/release/701' }] }))).at(-1), ['Apply', true]);
});

test('each button is there only for whom it is allowed', () => {
  assert.deepEqual(buttons(allowing().buildDiscogsLacksHtml(albumOf(NOT_FOUND))), []);
  assert.deepEqual(buttons(allowing(OWNER[0]).buildDiscogsLacksHtml(albumOf(NOT_FOUND))), [['Not on Discogs', false]]);
  assert.deepEqual(buttons(allowing(OWNER[1]).buildDiscogsLacksHtml(albumOf(NOT_FOUND))), [['Apply', false]]);
});

test('an edition Discogs lacks shows the closest one and, for each track that differs, how', () => {
  const context = allowing(...OWNER);
  const html = context.buildDiscogsLacksHtml(albumOf({ ...NO_EDITION, closest: { ...CLOSEST, tracks: TRACKS, album_differs: ['It has 2 discs, your album 1'] } }));
  assert.match(html, /href="https:\/\/www\.discogs\.com\/release\/600"/);
  assert.doesNotMatch(html, /<Boats>|release\/700/, 'only the closest edition is shown');
  const shown = text(html);
  for (const part of ['Discogs has this album, but not this edition. None of the 14 editions compared fits your files.', 'Closest edition on Discogs',
    'It has 2 discs, your album 1', 'On Discogs', 'Edition not on Discogs', '14 editions of this album compared with your files']) assert.ok(shown.includes(part), `${part}\n${shown}`);
  const rows = html.slice(html.indexOf('problematic-discogs-tracks')).match(/<div role="row" class="compact-data-table-row[\s\S]*?(?=<div role="row"|<p class="utility-detail-search)/g).map(text);
  assert.deepEqual(rows, ['3 Paper &lt;Boats&gt; 3:20 Not on this edition', '4 Low Tide Low Tide 5:00 1:35 Another length',
    '5 Lantern Lantern Hill 3:00 Track title: Lantern \u2192 Lantern Hill', '— Iron 2:00 Track 9, not in your files']);
  assert.doesNotMatch(shown, /is not on it: Lantern/, 'what the table says is not said again');
  assert.match(html, /data-discogs-missing="edition"/);
  assert.ok(text(context.buildDiscogsLacksHtml(albumOf({ ...NO_EDITION, compared: 1 }))).includes('The one edition compared does not fit your files.'));
});

test('a track at another place says so, and an answer stored without its tracks says in words what differs', () => {
  const context = allowing(...OWNER);
  const moved = { position: '3', title: 'Low Tide', seconds: 300, remote_position: '5', remote_title: 'Low Tide', remote_seconds: 300, change: 'position' };
  assert.match(text(context.buildDiscogsLacksHtml(albumOf({ ...NO_EDITION, closest: { ...CLOSEST, tracks: [moved] } }))), /Position: 3 \u2192 5/);
  const { tracks, album_differs: _own, fits, ...old } = CLOSEST;
  const html = context.buildDiscogsLacksHtml(albumOf({ ...NO_EDITION, closest: old }));
  assert.ok(text(html).includes('1 of your 4 tracks is not on it: Lantern &lt;Hill&gt; It has 2 discs, your album 1'), text(html));
  assert.doesNotMatch(html, /problematic-discogs-tracks/);
});

test('without a closest edition the detail says none was found, and offers nothing to apply', () => {
  const html = allowing(...OWNER).buildDiscogsLacksHtml(albumOf({ ...NO_EDITION, closest: null }));
  assert.ok(text(html).startsWith('No matching release was found on Discogs. None of the 14 editions compared fits your files.'), text(html));
  assert.doesNotMatch(html, /Discogs has this album|Closest|Proposed|problematic-discogs-(tracks|suggestions)/);
  assert.deepEqual(buttons(html), [['Edition not on Discogs', false]]);
});

test('an edition that holds part of the files is the proposed one', () => {
  const shown = text(allowing(...OWNER).buildDiscogsLacksHtml(albumOf({ ...NO_EDITION, proposed: true })));
  for (const part of ['None of the 14 editions compared fits all your files. The proposed one holds part of them.', 'Proposed edition on Discogs']) {
    assert.ok(shown.includes(part), `${part}\n${shown}`);
  }
  assert.doesNotMatch(shown, /Closest edition/);
});

test('a pick is kept for the open album, and "Apply" connects that release through the album\u2019s own link field', () => {
  const context = allowing(...OWNER);
  const album = albumOf({ ...NOT_FOUND, seen: [...NOT_FOUND.seen, { ...NOT_FOUND.seen[0], id: 701, discogs_url: 'https://www.discogs.com/release/701' }] });
  const connected = [];
  let drawn = 0;
  Object.assign(context, { selectedProblematicItem: () => album, renderProblematicFiles: () => { drawn += 1; },
    connectAlbumLink: async (item) => { connected.push([item.key, item.musicbrainz_link_ui.value]); } });
  const press = () => context.handleMusicBrainzArtistProblemEvent({ type: 'click', preventDefault() {},
    target: { closest: (selector) => (selector.includes('[data-discogs-apply]') ? { dataset: { discogsApply: '1' } } : null) } });
  assert.equal(press(), true);
  assert.deepEqual(connected, [], 'nothing is picked yet');
  assert.equal(context.handleDiscogsLacksEvent({ type: 'change', target: { name: 'discogs-suggestion', value: '701' } }), true);
  assert.deepEqual([album.discogs_suggestion, drawn], ['701', 1]);
  press();
  assert.deepEqual(connected, [['a', 'https://www.discogs.com/release/701']]);
  assert.equal(context.handleDiscogsLacksEvent({ type: 'change', target: { name: 'another-choice', value: '1' } }), false);
});

test('once a Discogs release is connected the list is read again, and not for a page of another site', async () => {
  for (const [url, stored, reads] of [['https://www.discogs.com/ru/release/701-Tidewater', 'https://www.discogs.com/release/701', 1],
    ['https://shop.example/tidewater', 'https://shop.example/tidewater', 0]]) {
    const context = allowing(...OWNER);
    const album = albumOf(NOT_FOUND, { musicbrainz_link_ui: { value: url } });
    let loaded = 0;
    Object.assign(context, { showAlbumLink() {}, showToast() {}, musicBrainzInfoWebUrl: (value) => value,
      saveMusicBrainzAlbumWebPage: async () => ({ status: 'saved' }),
      readAlbumPage: async () => ({ state: null, resources: [{ url: stored, site: 'a site', removable: true }] }),
      loadProblematicFiles: async (force) => { assert.equal(force, true); loaded += 1; } });
    await context.connectAlbumLink(album);
    assert.equal(loaded, reads, url);
  }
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
  const event = { type: 'click', preventDefault() {}, target: { closest: (selector) => (selector.includes('[data-not-on-discogs]') ? button : null) } };
  assert.equal(context.handleMusicBrainzArtistProblemEvent(event), true);
  assert.deepEqual(kept, [['a::b', 'album']]);
});
