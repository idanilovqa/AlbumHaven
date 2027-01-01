const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtime = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const context = vm.createContext({ window: {} });
for (const file of ['markup-format-helpers.js', 'album-research.js']) {
  vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context, { filename: file });
}
const text = (html) => html.replace(/<\/p>/g, '\n').replace(/<[^>]+>/g, '').trim();
const answer = (extra = {}) => ({ asked_state: 'release', verdict: 'same', reason: 'The lengths agree.', check_note: null,
  sources: [{ url: 'https://www.example.org/amber', site: 'example.org', title: 'Amber Cedar' }], replacements: [],
  proposed_release_mbid: null, proposed_release_title: null, provider: 'claude', model: 'claude-opus-5-6', ...extra });

test('an answer shows its verdict, reason, linked sources and who gave it', () => {
  const html = context.buildAlbumResearchHtml(answer());

  assert.equal(text(html), 'The match is right.\nThe lengths agree.\nSources: example.org\nAnswered by Claude (claude-opus-5-6)');
  assert.match(html, /<a class="ui-text-link ui-text-link--underlined" href="https:\/\/www\.example\.org\/amber" target="_blank" rel="noopener noreferrer">example\.org<\/a>/);
});

test('each answer about a match and about an album not found reads as what it is', () => {
  const first = (extra) => text(context.buildAlbumResearchHtml(answer(extra))).split('\n')[0];

  assert.equal(first({ verdict: 'not_same' }), 'The match is wrong.');
  assert.equal(first({ asked_state: 'release_group', verdict: 'not_sure' }), 'Not sure the match is right.');
  assert.equal(first({ asked_state: 'unresolved' }), 'Found on the web.');
  assert.equal(first({ asked_state: null, verdict: 'not_found' }), 'Not found anywhere.');
  assert.equal(first({ asked_state: 'unresolved', verdict: 'not_sure' }), 'Not sure what this is.');
  assert.equal(context.buildAlbumResearchHtml(null), '');
});

test('a proposed release and releases that could replace the album are links', () => {
  const html = context.buildAlbumResearchHtml(answer({ proposed_release_mbid: '22222222-2222-4222-8222-222222222222',
    proposed_release_title: 'Amber Cedar (1993)',
    replacements: [{ url: 'https://example.org/box', artist: 'Amberline', title: 'Box', year: 2001 }] }));

  assert.match(html, /Suggested release: <a [^>]*href="https:\/\/musicbrainz\.org\/release\/22222222-2222-4222-8222-222222222222"[^>]*>Amber Cedar \(1993\)<\/a>/);
  assert.match(text(html), /Could replace it: Amberline - Box \(2001\)/);
});

test('text from a web page is never markup, nor an address that is not one', () => {
  const html = context.buildAlbumResearchHtml(answer({ reason: '<img src=x onerror=alert(1)>',
    sources: [{ url: 'javascript:alert(1)', site: '<b>site</b>' }, { url: 'https://a.example/"onclick="x', site: 'a.example' }] }));

  assert.doesNotMatch(html, /<img|<b>|<a /);
  assert.match(html, /&lt;img/);
});

const fact = (extra = {}) => ({ subject_kind: 'release', disc_number: null, track_number: null, field: 'label', value: 'Cedar Records',
  role: null, url: 'https://www.example.org/amber', site: 'example.org', read_at: '2026-12-22T10:00:00+00:00', confidence: 'high', ...extra });

test('a fact from the web is one line with its value, pages, date read and how sure it is', () => {
  const html = context.buildWebFactsHtml([fact(), fact({ url: 'https://other.example/a', site: 'other.example', confidence: 'medium' }),
    fact({ subject_kind: 'track', disc_number: 1, track_number: 1, field: 'length', value: '200400' }),
    fact({ subject_kind: 'track', disc_number: 1, track_number: 2, field: 'length', value: '200400' }),
    fact({ field: 'person', value: 'Ada Reed', role: 'producer', confidence: 'medium' }),
    fact({ field: 'person', value: 'Lee Moss', role: 'other instrument', written: 'Kazoo', confidence: 'medium' }),
    fact({ field: 'note', value: '<b>Taped at home.</b>', confidence: 'low' })]);

  assert.deepEqual(text(html).split('\n'), ['Label: Cedar Records (example.org, read 2026-12-22, sure; other.example, read 2026-12-22, fairly sure)',
    'Track lengths: 2 (example.org, read 2026-12-22, sure)',
    'Credit: Ada Reed (producer) (example.org, read 2026-12-22, fairly sure)',
    'Credit: Lee Moss (Kazoo) (example.org, read 2026-12-22, fairly sure)',
    'Note: &lt;b&gt;Taped at home.&lt;/b&gt; (example.org, read 2026-12-22, not checked)']);
  assert.equal(context.buildWebFactsHtml([]), '');
});

test('the fields a provider lacks are named once each with a page', () => {
  const html = context.buildWebFactGapsHtml([{ field: 'label', count: 1, url: 'https://a.example/x', site: 'a.example' },
    { field: 'length', count: 9, url: 'https://a.example/x', site: 'a.example' }]);

  assert.equal(text(html), 'Found on the web, missing on MusicBrainz: Label (a.example), Track length ×9 (a.example)');
  assert.equal(context.buildWebFactGapsHtml(undefined), '');
});

test('pages that did not prove the album are listed with why, and one without lengths is told apart', () => {
  const page = (site, problem, names_tracks = false) => ({ url: `https://${site}/1`, site, round: 2, problem, names_tracks });
  const html = context.buildAlbumResearchHtml(answer({ asked_state: null, verdict: 'not_sure', sources: [], tried: [
    page('a.example', 'It lists 9 tracks; there are 8 files.'), page('b.example', 'It gives no track lengths.', true),
    page('c.example', null)] }));
  assert.match(text(html), /a\.example: It lists 9 tracks; there are 8 files\.\nb\.example: It names this album and its tracks, but gives no lengths\./);
  assert.doesNotMatch(html, /c\.example/);
});
